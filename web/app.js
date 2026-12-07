import {icon,paintIcons} from "./icons.js";
import {createChat} from "./chat.js";
import {createLibrary} from "./assets.js";
import {createQuickFilm} from "./quick.js";

const $=(s)=>document.querySelector(s);
const esc=(s)=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const url=(key)=>"/media/"+key.split("/").map(encodeURIComponent).join("/");
const saveVideo=(file,cls="button light")=>`<a class="${cls}" href="${url(file)}?download=1" download>保存 MP4</a>`;
const pad=n=>String(n).padStart(2,"0");
const tc=n=>pad(Math.floor(n/60))+":"+pad(Math.floor(n)%60);
const session=$('meta[name="studio-session"]').content;
const S={p:null,projects:[],sid:null,page:"board",tab:"shot",jobs:[],cfg:{},time:0,playing:false,muted:false};
const projectPages=["board","brief","chat","jobs"];
let dirty={},formatEdits={},saving=null,saveTimer,toastTimer,frame,lastTick,stageKey="",polling=false,jobSignature="";
let pendingRemoval=[], projectLoad=0, jobsVersion=0;
const total=()=>S.p?.shots.reduce((v,s)=>v+s.duration,0)||0;
const shot=()=>S.p?.shots.find(s=>s.id===S.sid);
const hasEdits=()=>Object.keys(dirty).length>0||Object.keys(formatEdits).length>0;
const shotSpecs=s=>`Wan 3.0 · ${s.duration} 秒 · ${S.p.quality}`;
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
const area=(name,value,rows=3,placeholder="")=>`<textarea data-field="${name}" rows="${rows}" maxlength="12000" placeholder="${esc(placeholder)}">${esc(value)}</textarea>`;
const kinds={board:"生成剧本与分镜",prompt:"生成提示词",video:"生成镜头",rough:"整片试拍",image:"生成资产图",quick:"快速出片",export:"本地导出"};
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
  $("#dialog-body").innerHTML=`<div class="modal-head"><h2>${esc(title)}</h2>${mini("close","关闭","close")}</div>${body}<div class="modal-error" role="alert"></div>${foot?'<hr class="divider"><div class="form-actions">'+foot+"</div>":""}`;
  if(!dlg.open)dlg.showModal();
}
function close(){if($("#dialog").open)$("#dialog").close()}
function fail(err){const msg=err.message||String(err);if($("#dialog").open&&$(".modal-error"))$(".modal-error").textContent=msg;else toast(msg);}
const taskChat=createChat(api,esc,fail,id=>{
  forgetJob(id);
  if(S.page==="chat"){S.page="jobs";render();poll().catch(fail);toast("这条任务已删除");}
});
const quick=createQuickFilm({api,esc,url,button,modal,close,fail,openJob:async job=>{
  await listProjects();
  if(!S.projects.some(p=>p.id===job.project))throw Error("这次制作的项目已删除，可以用原素材重新制作。");
  S.page="jobs";if(await openProject(job.project))await openChat(job.id,"quick");
}});
const library=createLibrary({api,esc,url,button,field,modal,close,toast,fail,project:()=>S.p,shot,
  updateProject:p=>{S.p=p;stageKey="";render()},generate:async image=>{
    S.cfg=await api("/api/settings");
    if(!S.cfg.hasKey||!S.cfg.qwen)throw Error(!S.cfg.hasKey?"请先在套餐设置中保存 Key。":"请先运行 setup.cmd 安装 Qwen Code。");
    const job=await api(root()+"/jobs","POST",{kind:"image",image});
    close();await openChat(job.id,"image");await poll();
  }});
function setProject(p,sid=null){
  taskChat.leave();
  pause();clearTimeout(saveTimer);S.p=p;S.sid=p?.shots.find(s=>s.id===sid)?.id||p?.shots[0]?.id||null;
  S.time=S.sid?startOf(S.sid):0;dirty={};formatEdits={};stageKey="";S.tab="shot";
  if(p)localStorage.setItem("studio-project",p.id);else localStorage.removeItem("studio-project");
  render();
}
async function openProject(id){
  await flush();
  return loadProject(id);
}
async function loadProject(id){
  const load=++projectLoad;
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
  S.jobs=[];jobSignature="";setProject(project);await poll();return true;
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
  const current=p.id===S.p?.id?" · 当前打开":"";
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
    <p class="hint">项目、分镜和任务记录将从工作台删除。素材库及本地媒体、导出文件会保留。</p>`,
    button("close","取消","light")+button("remove-projects","确认删除","light danger","trash"));
}
async function removeProjects(){
  const projects=pendingRemoval.map(({id,revision})=>({id,revision}));
  if(!projects.length)return;
  let remaining;
  try{remaining=await api("/api/projects","DELETE",{projects});}
  catch(err){
    if(err.status===409)await confirmRemoval(projects.map(p=>p.id));
    throw err;
  }
  pendingRemoval=[];close();await reconcileProjects(remaining);
  toast(`已删除 ${projects.length} 个项目`);
}
function renderNav(){
  $("#projects").innerHTML=S.projects.map(p=>`<div class="project-row"><button type="button" data-do="project" data-id="${p.id}" class="project-open ${S.p?.id===p.id?"selected":""}" title="${esc(p.name)} · ${p.count} 个镜头 · ${p.duration} 秒">${icon("folder")}<span>${esc(p.name)}</span></button>
    <button type="button" class="project-remove" data-do="ask-remove-project" data-id="${p.id}" title="删除项目" aria-label="删除项目 ${esc(p.name)}，${p.count} 个镜头，${p.duration} 秒">${icon("trash")}</button></div>`).join("");
  $("#manage-projects").disabled=!S.projects.length;
  document.querySelectorAll("#nav button").forEach(b=>b.classList.toggle("active",b.dataset.page===(S.page==="chat"?"jobs":S.page)));
  $("#key-dot").classList.toggle("on",!!S.cfg.hasKey);
  const count=S.jobs.filter(j=>["running","ready","paused"].includes(j.status)).length;
  $("#job-count").textContent=count||"";
}
function header(){
  const workspaceTitle={settings:"套餐设置",assets:"资产库",quick:"快速出片"}[S.page];
  $("#project-name").textContent=workspaceTitle||S.p?.name||"本地项目";
  $("#crumb-title").textContent={board:"分镜工作台",brief:"剧本与简报",jobs:"任务与导出",chat:"创作对话",assets:"资产库",settings:"套餐设置",quick:"快速出片"}[S.page];
  $(".head-actions").hidden=!!workspaceTitle||!S.p;
  $("#project-meta").hidden=!!workspaceTitle||!S.p;
  if(!S.p)return;
  const wide=S.p.ratio==="9:16"||S.p.ratio==="3:4"?"竖屏":S.p.ratio==="1:1"?"方形":"横屏";
  $("#project-meta").innerHTML=[[icon("ratio"),S.p.ratio+" "+wide],[icon("monitor"),S.p.quality],[icon("film"),S.p.shots.length+" 个镜头"],[icon("clock"),total()+" 秒"]].map(([i,v])=>"<span>"+i+esc(v)+"</span>").join("");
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
  const view=!S.p&&projectPages.includes(S.page)?"empty":S.page;
  for(const page of ["board","brief","jobs","chat","assets","settings","quick","empty"])$("#"+page+"-view").hidden=view!==page;
  if(view==="empty"){status("本地工作台");return;}
  if(S.page==="board"){timeline();inspector();stage();updateTransport();}
  if(S.page==="brief")briefPage();
  if(S.page==="jobs")jobsPage();
  if(S.page==="chat")chatResult();
  if(S.page==="assets")library.render();
  if(S.page==="settings")settingsPage();
  status();
}
function timeline(){
  $("#shot-count").textContent=pad(S.p.shots.length);
  $("#strip").innerHTML=S.p.shots.map((s,i)=>{
    const clip=chosen(s);
    const ref=previewImage(s);
    const thumb=ref?`<img src="${url(ref)}" alt="" draggable="false">`:clip?`<video src="${url(clip.file)}#t=0.1" muted preload="metadata"></video>`:icon("image");
    return `<button class="shot-card ${s.id===S.sid?"selected":""}" data-do="select" data-id="${s.id}" draggable="true" aria-label="选择镜头 ${i+1} ${esc(s.title)}"><div class="thumb">${thumb}<span class="badge-time">${s.duration}s</span></div><div class="cap"><span class="shot-num">${pad(i+1)}</span>${esc(s.title)}</div></button>`;
  }).join("")||'<span class="empty-strip">添加第一个镜头，或从创作简报生成分镜。</span>';
}
function stage(){
  const s=shot(),v=chosen(s),ref=previewImage(s),key=[s?.id,ref,v?.id].join("|");
  if(stageKey===key)return;stageKey=key;
  let media="";
  if(v)media=`<video id="screen-video" src="${url(v.file)}" playsinline preload="metadata"></video>`;
  else if(ref)media=`<img src="${url(ref)}" alt="${esc(s.title)}的参考画面">`;
  const ix=S.p.shots.findIndex(s=>s.id===S.sid)+1;
  $("#preview-frame").innerHTML=(media?`<div class="frame-media">${media}</div>`:`<div class="empty-stage">${icon("image")}<div>${s?"添加参考图或生成视频":"还没有分镜"}</div></div>`)+(s?`<div class="stage-tag"><span class="stage-no">SHOT ${pad(ix)}</span><span>·</span>${v?"视频版本":"分镜预演"}</div>`:"");
  const video=$("#screen-video");
  if(video){video.muted=S.muted;video.addEventListener("loadedmetadata",()=>{video.currentTime=Math.max(0,Math.min(S.time-startOf(s.id),video.duration||0));if(S.playing)video.play().catch(()=>{});},{once:true});}
}
function updateTransport(){
  const end=total();$("#time").textContent=tc(S.time)+" / "+tc(end);
  const slider=$("#scrub");slider.max=String(end||1);slider.value=String(S.time);
  document.querySelector('[data-do="play"]').innerHTML=icon(S.playing?"pause":"play");
  document.querySelector('[data-do="mute"]').innerHTML=icon(S.muted?"mute":"volume");
}
function pause(){S.playing=false;cancelAnimationFrame(frame);$("#screen-video")?.pause();if($("#scrub"))updateTransport()}
function seek(t,scroll=false){
  S.time=Math.max(0,Math.min(total(),t));
  let end=0;const s=S.p.shots.find(s=>{end+=s.duration;return S.time<end})||S.p.shots.at(-1);
  if(s&&s.id!==S.sid){S.sid=s.id;timeline();inspector();stage();if(scroll)$(".shot-card.selected")?.scrollIntoView({block:"nearest",inline:"nearest"});}
  updateTransport();
}
async function playback(){
  await flush();if(S.playing){pause();return}if(!total())return;
  if(S.time>=total())seek(0);S.playing=true;lastTick=performance.now();
  const vid=$("#screen-video");if(vid){vid.currentTime=Math.min(vid.duration||0,S.time-startOf(S.sid));vid.play().catch(()=>{});}
  function tick(t){if(!S.playing)return;const n=S.time+(t-lastTick)/1000;lastTick=t;seek(n,true);if(n>=total())pause();else frame=requestAnimationFrame(tick)}
  frame=requestAnimationFrame(tick);
}
function promptRefs(s){
  const refs=s.reference?[{file:s.reference,name:"镜头参考图"}]:[];
  for(const id of s.assetIds||[]){
    const a=S.p.shotAssets?.[id];
    if(a)refs.push({file:a.file,name:(a.category==="character"?"人物":"场景")+" · "+a.name});
  }
  return refs;
}
function inspector(){
  const s=shot(),idx=S.p.shots.findIndex(s=>s.id===S.sid);
  $("#inspector-no").textContent=s?"SHOT "+pad(idx+1):"";
  if(!s){$("#inspector").innerHTML=`<div class="empty">${icon("board")}请选择或添加镜头。</div>`;return}
  const tabs=[["shot","镜头"],["prompt","提示词"],["takes","版本 "+s.takes.length]].map(([key,n])=>`<button class="${S.tab===key?"active":""}" data-do="tab" data-tab="${key}">${n}</button>`).join("");
  let fields="";
  if(S.tab==="shot"){
    fields=field("镜头名称",fieldText("title",s.title,'maxlength="120"'))+
      '<div class="field-grid narrow">'+field("景别与运镜",fieldText("camera",s.camera,'placeholder="如：特写 · 推近"'))+
      field("时长（秒）",fieldText("duration",s.duration,'type="number" min="2" max="30" step="1"'))+"</div>"+
      field("画面描述",area("visual",s.visual,3,"描述主体和动作"))+field("旁白 / 字幕",area("line",s.line,2,"可留空"))+
      '<div class="field-title"><span>参考图</span>'+action("ref","选择图片","plus")+"</div>"+
      (s.reference?`<div class="reference-row"><img src="${url(s.reference)}" alt=""><span class="secondary">图 1 · 外观参考</span>${action("clear-ref","移除")}</div>`:'<div class="secondary">可单独上传镜头参考图。</div>')+library.shotPanel(s);
  }else if(S.tab==="prompt"){
    const refs=promptRefs(s);
    const pictures=refs.length?`<div class="prompt-refs" aria-label="本次生成使用的参考图">${refs.map((r,i)=>
      `<figure title="${esc(r.name)}"><img src="${url(r.file)}" alt="${esc(r.name)}"><figcaption>图${i+1} · ${esc(r.name)}</figcaption></figure>`).join("")}</div>`:"";
    fields=field("万相生成提示词",area("prompt",s.prompt,9,"主体、动作、运镜、声音和画面结束方式"))+
      pictures+button("generate-prompt","生成提示词","light wide","spark")+
      `<p class="hint prompt-hint">${refs.length?`云端 DeepSeek 将参考以上 ${refs.length} 张图生成。`:"当前镜头未添加参考图，可按镜头文字生成。"}结果可预览后采用。</p>`;
  }else{
    const versions=s.takes.map((v,i)=>{
      const select=v.id===s.selected?'<span class="tag">使用中</span>':`<button class="text-btn" data-do="take" data-id="${v.id}">使用</button>`;
      return `<div class="take-row ${v.id===s.selected?"selected":""}">${icon("film")}<span>版本 ${i+1} · ${esc(v.source)}</span>${select}${saveVideo(v.file,"text-btn")}</div>`;
    }).join("");
    fields=button("upload-video","导入本地 MP4","light wide","plus")+'<div class="versions">'+(versions||'<div class="empty">此镜头还没有视频版本。</div>')+"</div>";
  }
  $("#inspector").innerHTML=`<div class="inspector-body"><div class="tabs">${tabs}</div>${fields}<div class="title-row"><strong>镜头操作</strong><div class="shot-tools">${mini("move-left","镜头向前","left",idx===0?"disabled":"")}${mini("move-right","镜头向后","right",idx===S.p.shots.length-1?"disabled":"")}${mini("delete","删除镜头","trash")}</div></div><div class="inspector-foot">${button("generate","生成此镜头","accent wide","spark")}<span class="secondary" id="shot-specs">${shotSpecs(s)}</span></div></div>`;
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
      if(!isFormat){timeline();updateTransport();}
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
  return field("项目名称",`<input name="name" maxlength="100" required value="${esc(p.name)}">`)+
    field("创作简报",`<textarea name="brief" rows="4" maxlength="12000" placeholder="拍什么、给谁看、希望观众记住什么">${esc(p.brief)}</textarea>`)+
    field("视觉风格",`<input name="style" maxlength="400" value="${esc(p.style)}" placeholder="如：写实、暖色、浅景深">`)+
    '<div class="field-grid">'+formatFields(p)+"</div>"+
    field("目标片长（秒）",`<input type="number" name="target" value="${p.target}" min="2" max="600" required>`);
}
function readForm(selector){const form=$(selector);if(!form.reportValidity())throw Error("请检查项目名称和目标时长。");const d=Object.fromEntries(new FormData(form));return {...d,target:Number(d.target)}}
function briefPage(){
  $("#brief-view").innerHTML=`<div class="brief-grid"><section class="panel"><div class="section-head"><h2>创作简报</h2></div><form id="brief-form">${projectForm(S.p)}</form><div class="form-actions">${button("save-brief","保存简报","light","check")}${button("gen-board","生成剧本与分镜","accent","spark")}</div></section><section class="panel"><div class="section-head"><h2>剧本</h2></div><p class="copy">${esc(S.p.script||"生成并采用一份分镜草案后，剧本会显示在这里。")}</p><hr class="divider"><p class="hint">DeepSeek V4.1 Flash · 百炼 Token Plan</p></section></div>`;
}
function quickResult(job){
  try{return JSON.parse(job.result)||{}}catch{return {}}
}
function filmActions(job){
  const id=job.id, project=quickResult(job).project;
  return button("watch-film","播放成片","light","play",`data-id="${id}"`)+
    `<a class="button accent" href="/api/exports/${id}/film.mp4" download>保存 MP4</a><a class="button light" href="/api/exports/${id}/subtitles.srt" download>字幕 SRT</a>`+
    (project?button("project","编辑分镜","light","board",`data-id="${esc(project)}"`):"");
}
function resumeAction(job){
  const part=job.kind==="quick"&&quickResult(job).failedPart;
  return part?button("retry-part","重生成第 "+part+" 段","light","",`data-id="${job.id}" data-part="${part}"`):
    button("resume","继续原任务","light","",`data-id="${job.id}"`);
}
const jobTitle=j=>[kinds[j.kind]||j.kind,S.p.shots.find(s=>s.id===j.shot)?.title].filter(Boolean).join(" · ");
const jobTime=j=>new Date(j.created).toLocaleString("zh-CN",{hour12:false});
function askDeleteJob(id){
  const j=S.jobs.find(job=>job.id===id);
  if(!j)return;
  const detail=j.status==="ready"?"删除后将无法采用这份草案。":
    j.status==="running"?(j.kind==="export"?"工作台将停止本次导出。":"工作台将停止跟进这条任务。已提交到百炼的请求可能继续执行。"):"";
  modal("删除这条任务？",`<div class="removal-row"><span><strong>${esc(jobTitle(j))}</strong><small>${esc(jobTime(j))} · ${esc(statuses[j.status])} · ${esc(j.message)}</small></span></div>
    <p class="modal-copy">${detail}项目分镜、素材和已导出的文件会保留。</p>`,
    button("close","取消","light")+button("delete-job","确认删除","light danger","trash",`data-id="${esc(id)}"`));
}
function forgetJob(id){
  jobsVersion++;
  quick.forgetJob(id);
  S.jobs=S.jobs.filter(j=>j.id!==id);jobSignature=null;
}
async function deleteJob(id){
  await api("/api/jobs/"+id,"DELETE");
  forgetJob(id);
  renderNav();if(S.page==="jobs"&&S.p)jobsPage();
  if($('#dialog [data-do="delete-job"]')?.dataset.id===id)close();
  toast("已删除这条任务");
}
function jobsPage(){
  const rows=S.jobs.map(j=>{
    let buttons="";
    const status=statuses[j.status];
    if(j.kind!=="export")buttons+=button("conversation","打开对话","light","",`data-id="${j.id}"`);
    if(j.status==="ready")buttons+=button("review","预览草案","accent","script",`data-id="${j.id}"`);
    if(["paused","error"].includes(j.status)&&j.kind!=="export")buttons+=resumeAction(j);
    if(j.kind!=="export"&&["paused","error","ready"].includes(j.status))buttons+=button("close-job","关闭","subtle","",`data-id="${j.id}"`);
    if(j.kind==="export"&&j.status==="done")buttons+=`<a class="button light" href="/api/exports/${j.id}/film.mp4" download>MP4</a><a class="button light" href="/api/exports/${j.id}/subtitles.srt" download>SRT</a>${button("reveal","打开文件夹","light","folder",`data-id="${j.id}"`)}`;
    if(j.kind==="image"&&j.status==="done"&&library.byId(j.id))buttons+=button("asset-detail","查看资产图","light","image",`data-id="${j.id}"`);
    const target=S.p.shots.find(s=>s.id===j.shot);
    if(j.status==="done"&&["video","rough"].includes(j.kind)){
      const takes=j.kind==="rough"?S.p.roughs:target?.takes;
      const version=takes?.find(v=>v.id===j.id);
      if(version)buttons+=saveVideo(version.file);
    }
    if(j.kind==="quick"&&j.status==="done")buttons+=filmActions(j);
    buttons+=button("ask-delete-job","删除","subtle danger","trash",`data-id="${esc(j.id)}" aria-label="删除任务 · ${esc(jobTitle(j))} · ${esc(jobTime(j))}"`);
    return `<div class="task-row"><div><div class="task-head"><b>${esc(jobTitle(j))}</b><span class="status-pill">${esc(status)}</span></div><p class="hint">${esc(jobTime(j))} · ${esc(j.message)}</p></div><div class="form-actions">${buttons}</div></div>`;
  }).join("");
  const rough=S.p.roughs.map((v,i)=>`<p class="title-row"><span>整片试拍 · 版本 ${i+1}</span><button class="text-btn" data-do="view-rough" data-id="${v.id}">播放视频</button></p>`).join("");
  $("#jobs-view").innerHTML=`<section class="panel"><div class="section-head"><h2>任务与导出</h2>${button("rough","整片试拍","light","camera")}</div>${rough}${rows||'<div class="empty">'+icon("queue")+'还没有任务。生成分镜、镜头或导出视频后，可在这里查看进度。</div>'}</section>`;
}
async function poll(){
  if(polling||!S.p)return;polling=true;const pid=S.p.id,version=jobsVersion,quickId=quick.jobId;
  const current=()=>S.p?.id===pid&&jobsVersion===version;
  try{
    const jobs=await api("/api/projects/"+pid+"/jobs");if(!current())return;
    quick.checkJobs(pid,jobs,quickId);
    const sig=jobs.map(j=>j.id+j.status+j.message+(j.result||"")).join("|");
    if(S.page==="assets"||(sig!==jobSignature&&jobs.some(j=>j.kind==="image"&&j.status==="done")))await library.refresh();
    if(!current())return;
    if(sig!==jobSignature){
      S.jobs=jobs;renderNav();
      if(jobs.some(j=>j.status==="done"&&["video","rough","quick"].includes(j.kind))){
        if(hasEdits()||saving)return;
        const p=await api("/api/projects/"+pid);
        if(!current()||hasEdits()||saving)return;
        if(p.revision>S.p.revision){S.p=p;if(!S.sid&&p.shots.length)S.sid=p.shots[0].id;header();if(S.page==="board"){stage();timeline();inspector();}}
      }
      jobSignature=sig;
      if(S.page==="jobs")jobsPage();
      if(S.page==="chat")chatResult();
    }
  }catch(err){
    if(err.status!==404)throw err;
    if(S.p?.id===pid){await reconcileProjects(await api("/api/projects"));toast("项目列表已更新");}
  }finally{polling=false}
}
async function go(page){await flush();pause();if(page!=="chat")taskChat.leave();S.page=page;render();if(page==="jobs")await poll();if(page==="assets")await library.refresh();if(page==="quick")await quick.refresh()}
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
  if(j.status==="ready")actions=button("review","预览草案","accent","script",`data-id="${j.id}"`);
  if(j.status==="done"&&["video","rough"].includes(j.kind)){
    const take=(j.kind==="rough"?S.p.roughs:target?.takes)?.find(v=>v.id===j.id);
    if(take)actions=saveVideo(take.file);
  }
  if(["paused","error"].includes(j.status))actions=resumeAction(j);
  if(j.kind==="quick"&&j.status==="done")actions=filmActions(j);
  el.innerHTML=`<span>${esc(j.message)}</span>${actions}`;
}
async function openChat(id,kind){
  const j=S.jobs.find(j=>j.id===id)||{id,kind,shot:["video","prompt"].includes(kind)?S.sid:null,status:"running"};
  const target=S.p.shots.find(s=>s.id===j.shot);
  await go("chat");
  const opened=taskChat.open(j,kinds[j.kind]+(target?" · "+target.title:""));
  chatResult();
  await opened;
}
function settingsPage(){
  const c=S.cfg;
  $("#settings-view").innerHTML=`<div class="settings-layout"><form id="providers-form" class="panel"><div class="section-head"><h2>百炼 Token Plan</h2><span class="status-pill">${c.hasKey?"密钥已配置":"等待配置"}</span></div>${field("套餐 API Key",`<input type="password" name="key" autocomplete="off" spellcheck="false" placeholder="${c.hasKey?"已配置 · 输入新 Key 可替换":"sk-sp-…"}">`)}<p class="hint">${c.persistentKey?"Key 使用当前 Windows 账户加密存储。":"Key 从环境变量或当前会话读取。"}</p><hr class="divider"><h3>剧本与提示词 · DeepSeek</h3>${field("模型",`<select name="textModel">${options(["deepseek-v4.1-flash","deepseek-v4.1-flash-1017"],c.textModel)}</select>`)}${field("文本 Base URL",`<input name="textBase" spellcheck="false" required value="${esc(c.textBase)}">`)}<hr class="divider"><h3>人物与场景资产图 · 千问</h3>${field("模型",`<input readonly value="${esc(c.imageModel)}">`)}${field("图像生成接口",`<input readonly value="${esc(c.imageSubmit)}">`)}<hr class="divider"><h3>视频生成 · 万相</h3>${field("模型",`<select name="videoModel">${options(["wan3.0-video"],c.videoModel)}</select>`)}${field("视频提交接口",`<input name="videoSubmit" spellcheck="false" required value="${esc(c.videoSubmit)}">`)}${field("任务查询接口",`<input readonly value="${esc(c.videoQuery)}">`)}<div class="form-actions">${button("save-key","保存配置","accent","check")}</div></form><section class="panel settings-side"><div class="section-head"><h2>本机接入状态</h2></div><ul class="facts"><li>套餐密钥<b>${c.hasKey?"已就绪":"尚未配置"}</b></li><li>Qwen Code<b>${c.qwen?"已安装":"需运行 setup.cmd"}</b></li><li>视频导出组件<b>${c.ffmpeg?"可用":"需运行 setup.cmd"}</b></li></ul><p class="hint">在映格内开始创作对话，使用北京地域的套餐额度。实际 Credits 可在百炼订阅页查看。</p><div class="form-actions">${button("check-local","刷新状态","light","check")}</div>${c.hasKey?'<hr class="divider">'+action("ask-clear-key","移除本机密钥"):""}</section></div>`;
}
async function settings(){ S.cfg=await api("/api/settings");close();await go("settings"); }
async function startCloud(kind){
  await flush();S.cfg=await api("/api/settings");
  if(!S.cfg.hasKey||!S.cfg.qwen){await settings();toast(!S.cfg.hasKey?"请先配置你的套餐 Key。":"请先运行 setup.cmd 安装 Qwen Code。");return}
  const title=kinds[kind],clip=kind==="video"?shot()?.duration:total();
  if(kind==="rough"&&(!clip||clip>30))throw Error("整片试拍支持 2–30 秒，请调整时长或逐镜生成。");
  let text="DeepSeek 将读取当前项目的创作资料，返回可编辑的草案。", submit="开始对话";
  if(kind==="prompt"){
    const count=promptRefs(shot()).length;
    text=count?`将把当前镜头的 ${count} 张参考图和镜头文字发送给云端 DeepSeek。生成后可预览并采用。`:"当前镜头没有参考图。云端 DeepSeek 将根据已填写的镜头文字生成提示词。";
    submit=count?"生成提示词":"按文字生成";
  }else if(kind==="video"||kind==="rough"){
    text=`${clip} 秒 · ${esc(S.p.ratio)} · ${esc(S.p.quality)}。采用 Wan 3.0，生成将消耗套餐 Credits。`;
  }
  modal(title,`<p class="modal-copy">${text}</p>`,
    button("close","返回","light")+button("launch",submit,"accent","spark",`data-kind="${kind}"`));
}
function exportDialog(){
  if(!S.p.shots.length)throw Error("请先添加分镜。");
  const ready=S.p.shots.filter(chosen).length,all=ready===S.p.shots.length;
  modal("导出视频",`<p class="modal-copy">${esc(S.p.name)} · ${total()} 秒 · ${esc(S.p.ratio)} · ${S.p.quality}</p><label class="choice"><input type="radio" name="mode" value="preview" ${!all?"checked":""}>分镜预演<small>依序使用选中的视频、参考图或镜头名卡。</small></label><label class="choice"><input type="radio" name="mode" value="film" ${all?"checked":"disabled"}>正式成片<small>已选择视频版本的镜头 ${ready} / ${S.p.shots.length}。</small></label><label class="check"><input type="checkbox" id="cap-opt" checked>将分镜字幕嵌入画面，同时保存 SRT 文件</label><label class="check"><input type="checkbox" id="voice-opt" ${S.p.narration?"checked":"disabled"}>混入旁白音轨</label>${button("voice","导入旁白","light","plus")} <span class="hint">${esc(S.p.narrationName||"WAV / MP3 / M4A")}</span>`,
    button("close","返回","light")+button("do-export","开始导出","accent","export"));
}
function upload(kind){
  const el=document.createElement("input");el.type="file";el.accept={reference:"image/png,image/jpeg,image/webp",video:"video/mp4",narration:".wav,.mp3,.m4a"}[kind];
  const pid=S.p.id,sid=S.sid;
  el.onchange=async()=>{if(!el.files.length)return;try{await flush();const form=new FormData();form.set("file",el.files[0]);form.set("kind",kind);if(sid)form.set("shot",sid);const p=await api("/api/projects/"+pid+"/upload","POST",form);if(S.p.id!==pid)return;S.p=p;stageKey="";render();if(kind==="narration")exportDialog();toast("素材已导入");}catch(err){fail(err)}};
  el.click();
}
async function reorder(ids){await flush();S.p=await api(root()+"/order","PUT",{ids,revision:S.p.revision});S.time=startOf(S.sid);render();}
async function perform(a,el){
  if(a==="close"){close();return}
  if(a.startsWith("quick-")){await flush();return quick.handle(a,el)}
  if(a==="play"){await playback();return}
  if(a==="mute"){S.muted=!S.muted;const v=$("#screen-video");if(v)v.muted=S.muted;updateTransport();return}
  if(a==="full"){if(document.fullscreenElement)await document.exitFullscreen();else await $("#stage-wrap").requestFullscreen();return}
  await flush();
  if(a!=="select"&&S.playing)pause();
  if(a.startsWith("asset-"))return library.handle(a,el);
  switch(a){
    case "manage-projects":return manageProjects();
    case "ask-remove-project":return confirmRemoval([el.dataset.id]);
    case "ask-remove-selection":return confirmRemoval([...document.querySelectorAll("#project-picker input:checked")].map(input=>input.value));
    case "remove-projects":return removeProjects();
    case "nav":return go(el.dataset.page);
    case "brief":return go("brief");
    case "retry-part":await api("/api/jobs/"+el.dataset.id+"/retry-part","POST",{part:Number(el.dataset.part)});await openChat(el.dataset.id,"quick");await poll();break;
    case "watch-film":modal("完整视频",`<video class="film-player" src="/api/exports/${el.dataset.id}/film.mp4?preview=1" controls autoplay playsinline></video>`,
      `<a class="button accent" href="/api/exports/${el.dataset.id}/film.mp4" download>保存 MP4</a>`);break;
    case "project":S.page="board";return openProject(el.dataset.id);
    case "select":pause();S.sid=el.dataset.id;S.time=startOf(S.sid);render();break;
    case "tab":S.tab=el.dataset.tab;inspector();break;
    case "new-project":modal("新建项目",'<form id="new-form">'+projectForm({name:"",brief:"",style:"",ratio:"9:16",quality:"720P",target:30})+"</form>",button("close","取消","light")+button("create","创建项目","accent","plus"));break;
    case "create":{const p=await api("/api/projects","POST",readForm("#new-form"));close();S.page="board";S.jobs=[];jobSignature="";setProject(p);await listProjects();break}
    case "save-brief":case "gen-board":{
      S.p=await api(root(),"PATCH",{...readForm("#brief-form"),revision:S.p.revision});header();await listProjects();status();if(a==="gen-board")await startCloud("board");else toast("简报已保存");break}
    case "add":{const p=await api(root()+"/shots","POST",{title:"镜头 "+pad(S.p.shots.length+1),revision:S.p.revision});setProject(p,p.shots.at(-1).id);$("#inspector input")?.focus();break}
    case "delete":modal("删除这个镜头？",`<p class="modal-copy">「${esc(shot().title)}」及其版本将从本项目的分镜序列中移除。</p>`,button("close","保留镜头","light")+button("do-delete","删除镜头","light danger","trash"));break;
    case "do-delete":{const p=await api(root()+"/shots/"+S.sid,"DELETE",{revision:S.p.revision});close();setProject(p);break}
    case "move-left":case "move-right":{const ids=S.p.shots.map(s=>s.id),i=ids.indexOf(S.sid),j=i+(a==="move-left"?-1:1);if(j>=0&&j<ids.length){[ids[i],ids[j]]=[ids[j],ids[i]];await reorder(ids)}break}
    case "ref":upload("reference");break;
    case "upload-video":upload("video");break;
    case "voice":upload("narration");break;
    case "take":case "clear-ref":S.p=await api(root()+"/shots/"+S.sid,"PATCH",a==="take"?{selected:el.dataset.id}:{clearReference:true});render();break;
    case "settings":await settings();break;
    case "check-local":await settings();toast("本机配置状态已刷新");break;
    case "ask-clear-key":modal("移除本机密钥？",'<p class="modal-copy">下次从此工作台生成时，需要重新填写套餐 Key。</p>',button("close","取消","light")+button("clear-key","移除密钥","light danger"));break;
    case "clear-key":S.cfg=await api("/api/settings","POST",{key:""});close();render();toast("本机保存的密钥已移除");break;
    case "save-key":{
      const form=$("#providers-form");if(!form.reportValidity())break;
      const values=Object.fromEntries(new FormData(form));
      if(!values.key.trim())delete values.key;
      S.cfg=await api("/api/settings","POST",values);render();toast("套餐与模型配置已保存");break}
    case "generate":await startCloud("video");break;
    case "generate-prompt":await startCloud("prompt");break;
    case "rough":await startCloud("rough");break;
    case "launch":{const kind=el.dataset.kind;const j=await api(root()+"/jobs","POST",{kind,shot:["prompt","video"].includes(kind)?S.sid:null});close();await openChat(j.id,kind);await poll();break}
    case "conversation":await openChat(el.dataset.id);break;
    case "ask-delete-job":return askDeleteJob(el.dataset.id);
    case "delete-job":return deleteJob(el.dataset.id);
    case "resume":await api("/api/jobs/"+el.dataset.id+"/resume","POST",{});await openChat(el.dataset.id);await poll();break;
    case "close-job":await api("/api/jobs/"+el.dataset.id+"/close","POST",{});await poll();break;
    case "review":{const j=S.jobs.find(j=>j.id===el.dataset.id),d=JSON.parse(j.result);
      let preview=d.prompt||d.script;if(d.shots)preview+="\n\n"+d.shots.map((s,i)=>pad(i+1)+"  "+s.title+" · "+s.duration+" 秒\n"+s.prompt).join("\n\n");
      modal("预览草案",`<div class="read-box">${esc(preview)}</div>${d.shots&&S.p.shots.length?'<p class="hint">采用后将创建一个新分镜项目，现有镜头和版本可在原项目中继续使用。</p>':""}`,button("close","返回","light")+button("adopt","采用草案","accent","check",`data-id="${j.id}"`));break}
    case "adopt":{const p=await api("/api/jobs/"+el.dataset.id+"/adopt","POST",{});close();S.page="board";S.jobs=[];jobSignature="";setProject(p);await listProjects();await poll();break}
    case "view-rough":{const v=S.p.roughs.find(v=>v.id===el.dataset.id);modal("整片试拍",`<video style="width:100%" src="${url(v.file)}" controls></video><a class="button light" href="${url(v.file)}" download="试拍.mp4">保存 MP4</a>`);break}
    case "export":exportDialog();break;
    case "do-export":await api(root()+"/export","POST",{mode:$('input[name="mode"]:checked').value,captions:$("#cap-opt").checked,narration:$("#voice-opt").checked});close();await go("jobs");break;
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
$("#dialog").addEventListener("close",()=>$("#dialog video")?.pause());
$("#dialog").addEventListener("click",e=>{if(e.target===$("#dialog"))close()});
document.addEventListener("keydown",e=>{
  if(e.code==="Space"&&!$("#dialog").open&&S.page==="board"&&!e.target.closest("input,textarea,select,button")){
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
  setInterval(()=>poll().catch(()=>{}),2500);
}
boot().catch(err=>{status("启动失败");toast(err.message)});
