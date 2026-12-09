function formatSize(bytes){
  for(const [unit,scale] of [["GiB",1024**3],["MiB",1024**2],["KiB",1024]]){
    if(bytes>=scale)return (bytes/scale).toFixed(1)+" "+unit;
  }
  return bytes+" B";
}

export function createVideoLibrary({api,esc,icon,button,modal,close,toast,afterDelete}){
  const view=document.querySelector("#videos-view");
  const grid=view.querySelector("#video-grid"), project=view.querySelector("#video-project");
  const kind=view.querySelector("#video-kind"), search=view.querySelector("#video-search");
  const status=view.querySelector("#video-status"), count=view.querySelector("#video-count");
  const selectionBar=view.querySelector("#video-selection"), selectAll=view.querySelector("#video-select-all");
  const multiButton=view.querySelector("[data-do=video-multi]"), deleteSelected=view.querySelector("[data-do=video-batch-remove]");
  const dialog=document.querySelector("#dialog");
  const dates=new Intl.DateTimeFormat("zh-CN",{year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});
  const pageSize=36;
  let entries=[], scope="all", limit=pageSize, sequence=0, loading=true, error="";
  let selecting=false, matchingIds=[];
  const selected=new Set();
  const file=id=>"/api/videos/"+encodeURIComponent(id)+"/file";
  const item=id=>entries.find(v=>v.id===id);
  const projectMatch=u=>project.value==="all"||(u.project||"unknown")===project.value;

  function matchingUses(v){
    const term=search.value.trim().toLowerCase();
    return v.uses.filter(u=>projectMatch(u)&&(!kind.value||kind.value===u.kind)
      &&(!term||[u.projectName,u.title,u.kind].join(" ").toLowerCase().includes(term)));
  }
  function mark(v){
    const label=v.favorite?"取消收藏":"收藏";
    return button("video-favorite",label,"text-btn video-star","star",
      `data-id="${esc(v.id)}" aria-pressed="${v.favorite}"`);
  }
  function updateSelection(){
    selectionBar.hidden=!selecting;
    multiButton.textContent=selecting?"退出多选":"多选";
    multiButton.setAttribute("aria-pressed",String(selecting));
    multiButton.disabled=!selecting&&!entries.length;
    if(!selecting)return;
    const checked=matchingIds.filter(id=>selected.has(id)).length;
    selectAll.disabled=!matchingIds.length;
    selectAll.checked=checked>0&&checked===matchingIds.length;
    selectAll.indeterminate=checked>0&&checked<matchingIds.length;
    view.querySelector("#video-select-all-label").textContent=`全选当前结果（${matchingIds.length}）`;
    const size=entries.reduce((sum,v)=>sum+(selected.has(v.id)?v.size:0),0);
    const outside=selected.size-checked;
    view.querySelector("#video-selected-count").textContent=`已选 ${selected.size} 个 · ${formatSize(size)}`+
      (outside?`（含筛选外 ${outside} 个）`:"");
    deleteSelected.disabled=!selected.size;
  }
  function render(){
    for(const b of view.querySelectorAll("[data-do=video-scope]")){
      const active=b.dataset.scope===scope;
      b.classList.toggle("active",active);b.setAttribute("aria-pressed",String(active));
    }
    status.textContent=error||(loading?"正在读取本机视频…":"");
    status.hidden=!status.textContent;
    const visible=[];
    for(const v of entries){
      if(scope==="favorites"&&!v.favorite)continue;
      const uses=matchingUses(v);
      if(uses.length)visible.push({v,uses});
    }
    matchingIds=visible.map(({v})=>v.id);
    updateSelection();
    count.textContent=loading?"":`${visible.length} 个视频`;
    grid.innerHTML=visible.slice(0,limit).map(({v,uses})=>{
      const u=uses[0],key=esc(v.id),types=[...new Set(uses.map(row=>row.kind))].join(" / ");
      const badge=uses.some(row=>row.selected)?'<span class="video-used">使用中</span>':"";
      const open=selecting
        ?`<label class="video-open video-pick"><input type="checkbox" data-video-pick="${key}" aria-label="选择 ${esc(u.projectName)} · ${esc(u.title)}" ${selected.has(v.id)?"checked":""}>`
        :`<button type="button" class="video-open" data-do="video-play" data-id="${key}" aria-label="播放 ${esc(u.title)}">`;
      const action=selecting?button("video-play","预览","text-btn","play",`data-id="${key}"`):
        button("video-remove","删除","text-btn danger","trash",`data-id="${key}"`);
      return `<article class="video-card">
        ${open}
          <span class="video-cover"><img src="/api/videos/${key}/poster?v=${v.modified}" loading="lazy" decoding="async" alt="">${selecting?"":icon("play")}${badge}</span>
          <span class="asset-caption"><small>${esc(u.projectName)} · ${esc(types)}</small><strong>${esc(u.title)}</strong><small>${esc(dates.format(v.modified))}</small></span>
        ${selecting?"</label>":"</button>"}<div class="video-actions">${mark(v)}${action}</div></article>`;
    }).join("");
    if(!visible.length&&!loading&&!error){
      grid.innerHTML=`<p class="empty">${scope==="favorites"&&!entries.some(v=>v.favorite)?"还没有收藏。点视频上的星标即可加入。":entries.length?"没有符合条件的视频。":"生成、导入或导出视频后，可在这里查看。"}</p>`;
    }
    view.querySelector("[data-do=video-more]").hidden=visible.length<=limit;
  }
  grid.addEventListener("error",e=>{if(e.target.tagName==="IMG")e.target.hidden=true;},true);
  grid.addEventListener("change",event=>{
    const input=event.target;
    if(!selecting||!input.matches("[data-video-pick]"))return;
    if(input.checked)selected.add(input.dataset.videoPick);else selected.delete(input.dataset.videoPick);
    updateSelection();
  });
  selectAll.addEventListener("change",()=>{
    for(const id of matchingIds){
      if(selectAll.checked)selected.add(id);else selected.delete(id);
    }
    render();
  });
  function releasePlayer(){
    const player=dialog.querySelector("[data-library-player][src]");
    if(player){player.pause();player.removeAttribute("src");player.load();}
  }
  dialog.addEventListener("close",()=>{if(!dialog.open)releasePlayer();});
  for(const el of [project,kind,search]){
    el.addEventListener(el===search?"input":"change",()=>{limit=pageSize;render();});
  }
  function setEntries(rows){
    const prior=project.value, options=new Map();
    for(const v of rows)for(const u of v.uses)options.set(u.project||"unknown",u.projectName);
    project.innerHTML='<option value="all">全部项目</option>'+[...options].sort((a,b)=>a[1].localeCompare(b[1],"zh-CN"))
      .map(([id,name])=>`<option value="${esc(id)}">${esc(name)}</option>`).join("");
    project.value=options.has(prior)?prior:"all";
    entries=rows;
    const available=new Set(rows.map(v=>v.id));
    for(const id of selected)if(!available.has(id))selected.delete(id);
  }
  async function refresh(){
    const request=++sequence;
    try{
      const rows=await api("/api/videos");
      if(request!==sequence)return;
      setEntries(rows);error="";
    }catch(err){
      if(request!==sequence)return;
      error=err.message;
    }
    loading=false;render();
  }
  function play(v){
    const u=matchingUses(v)[0]||v.uses[0],key=esc(v.id);
    const filename=(u.projectName+"-"+u.title+".mp4").replace(/[<>:"/\\|?*]/g,"_");
    modal(u.title,`<p class="hint">${esc(u.projectName)} · ${esc(u.kind)} · ${esc(dates.format(v.modified))}</p>
      <video class="film-player" data-library-player controls autoplay playsinline preload="metadata" src="${file(v.id)}"></video>`,
      mark(v)+`<a class="button light" href="${file(v.id)}" download="${esc(filename)}">保存 MP4</a>`+
      button("video-remove","删除视频","subtle danger","trash",`data-id="${key}"`));
  }
  async function refreshMissing(){
    close();await refresh();toast("部分视频已移除，列表已刷新，请重新核对所选视频。");
  }
  async function confirmRemoval(ids,batch=false,notice=""){
    if(view.hidden||!ids.length)return;
    const picked=new Set(ids);
    const labels=new Map(entries.filter(v=>picked.has(v.id)).map(v=>[
      v.id,{...(matchingUses(v)[0]||v.uses[0]),time:dates.format(v.modified)}
    ]));
    const title=batch?`批量删除 ${ids.length} 个视频？`:"删除这个视频？";
    releasePlayer();
    modal(title,'<p class="hint" data-video-check role="status">正在检查所选视频的项目引用…</p>',button("close","取消"));
    const check=dialog.querySelector("[data-video-check]");
    let plan;
    try{plan=await api("/api/videos/deletion","POST",{ids});}
    catch(err){
      if(!check.closest("dialog[open]"))return;
      if(err.status===404)return refreshMissing();
      check.textContent="未能读取删除范围。";throw err;
    }
    if(view.hidden||!check.closest("dialog[open]"))return;
    const inUse=new Set();
    const rows=plan.videos.map(video=>{
      const u=labels.get(video.id)||{title:video.id,projectName:"未关联项目",time:""};
      const uses=video.affected.map(a=>{
        if(a.selected)inUse.add(a.project+"/"+a.shot);
        const impact=a.role==="original"?"移除整段播放入口":a.selected?"当前使用，删除后需重新选版":"移除这个版本";
        return `<li>${esc(a.projectName)} · ${esc(a.title)} · V${a.version}（${impact}）</li>`;
      }).join("");
      return `<li><strong>${esc(u.projectName)} · ${esc(u.title)}</strong><span class="hint">${esc(u.time)} · ${formatSize(video.size)}${video.favorite?" · 已收藏":""}</span>
        ${uses?`<ul class="video-impacts">${uses}</ul>`:""}${video.busy?`<p class="video-blocked">${esc(video.busy)}</p>`:""}</li>`;
    }).join("");
    const busy=plan.videos.filter(v=>v.busy);
    const skip=busy.length&&busy.length<ids.length?button("video-exclude-busy",`排除占用的 ${busy.length} 个`):"";
    modal(title,`<p class="modal-copy">将永久删除 ${ids.length} 个本机 MP4，预计释放 ${formatSize(plan.size)}。</p>
      ${inUse.size?`<p class="hint">删除后有 ${inUse.size} 个分镜需要重新选择视频版本。</p>`:""}
      ${plan.plans?`<p class="hint">有 ${plan.plans} 个剪辑方案引用所选视频，后续使用时需调整选片。</p>`:""}
      <ul class="video-removal-list">${rows}</ul>`,
      button("close","取消")+skip+button("video-delete",batch?`确认删除 ${ids.length} 个视频`:"确认删除","light danger","trash",busy.length?"disabled":""));
    dialog.querySelector("[data-do=video-delete]").review={ids,stamp:plan.stamp,batch};
    if(skip)dialog.querySelector("[data-do=video-exclude-busy]").available=plan.videos.filter(v=>!v.busy).map(v=>v.id);
    if(notice&&!busy.some(v=>v.busy===notice))dialog.querySelector(".modal-error").textContent=notice;
  }
  async function deleteReviewed(el){
    if(!el.review||!el.closest("dialog[open]"))return;
    const {ids,stamp,batch}=el.review;
    const cancel=el.parentElement.querySelector("[data-do=close]"), label=el.innerHTML;
    el.disabled=true;el.textContent="正在删除…";cancel.textContent="关闭";
    let result;
    try{result=await api("/api/videos","DELETE",{ids,stamp});}
    catch(err){
      if(el.closest("dialog[open]")){
        if(err.status===404)return refreshMissing();
        if(err.status===409)return confirmRemoval(ids,batch,err.message);
      }
      throw err;
    }finally{
      if(el.isConnected){el.disabled=false;el.innerHTML=label;cancel.textContent="取消";}
    }
    if(el.closest("dialog[open]"))close();
    const removed=new Set(ids);
    setEntries(entries.filter(v=>!removed.has(v.id)));
    if(batch&&!selected.size)selecting=false;
    render();
    await refresh();await afterDelete(result.projects);
    toast(result.deleted?`已删除 ${result.deleted} 个视频`:"所选视频已移除");
  }
  async function handle(action,el){
    if(action==="video-refresh")return refresh();
    if(action==="video-scope"){scope=el.dataset.scope;limit=pageSize;render();return;}
    if(action==="video-more"){limit+=pageSize;render();return;}
    if(action==="video-multi"){selecting=!selecting;selected.clear();render();return;}
    if(action==="video-batch-remove")return confirmRemoval([...selected],true);
    if(action==="video-delete")return deleteReviewed(el);
    if(action==="video-exclude-busy"&&el.closest("dialog[open]")){
      selected.clear();
      for(const id of el.available)selected.add(id);
      render();return confirmRemoval(el.available,true);
    }
    const v=item(el.dataset.id);
    if(!v){await refresh();return;}
    if(action==="video-play")return play(v);
    if(action==="video-remove")return confirmRemoval([v.id]);
    if(action==="video-favorite"){
      const result=await api("/api/videos/"+v.id+"/favorite","PUT",{favorite:!v.favorite});
      ++sequence;
      const current=item(v.id);
      if(current){current.favorite=result.favorite;render();}
      const inPlayer=document.querySelector("#dialog[open] [data-do=video-favorite]");
      if(inPlayer?.dataset.id===v.id&&current)inPlayer.outerHTML=mark(current);
    }
  }
  return {render,refresh,handle};
}
