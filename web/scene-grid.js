// The sheet and camera thumbnails use the same row-major order as the generation service.
export function sheetPreview(src,esc){
  return `<div class="grid-sheet"><img src="${esc(src)}" alt="场景多机位九宫格"><div aria-hidden="true">${Array.from({length:9},(_,i)=>`<span><b>${i+1}</b></span>`).join("")}</div></div>`;
}

export function gridPanel(scene,shot,{esc,url,button}){
  const grid=scene.grid,scope=`data-scene="${esc(scene.id)}"`;
  const selected=grid?.cells.find(c=>c.id===shot.sceneAngles?.[scene.id]);
  const setup=button("stage-grid-edit",grid?"更换九宫格":"设置九宫格","light","image",scope);
  if(!grid)return `<div class="scene-grid-section"><h3>本场景多机位九宫格</h3><p class="hint">可上传照片、选择资产图，或让 AI 根据当前场景生成。</p><div>${setup}</div></div>`;
  return `<div class="scene-grid-section"><div class="field-title"><h3>本场景多机位九宫格</h3>${setup}</div>
    <div class="scene-grid-cells">${grid.cells.map(c=>`<button type="button" class="grid-cell" data-do="stage-angle" ${scope} data-cell="${esc(c.id)}" aria-pressed="${selected?.id===c.id}" aria-label="本镜使用 ${c.number} 号机位"><img src="${url(c.file)}" alt=""><b>${c.number}</b></button>`).join("")}</div>
    <div class="field-title"><span>本镜主机位 · ${selected?selected.number+" 号":"自动"}</span>${selected?button("stage-angle","恢复自动","text-btn","",scope):""}</div>
    <div class="field-title"><span class="hint">点选一格可指定本镜主机位。</span>${button("stage-grid-remove","移除九宫格","text-btn","",scope)}</div></div>`;
}

export function gridEditor(ctx,assets,ui){
  const {scene,s,p}=ctx,{esc,url,modal,button,field,api,current,close,update,toast,openJob}=ui;
  const candidates=[scene,...assets.filter(a=>a.id!==scene.id&&!a.archived)];
  const selections={upload:[],library:[]},objectUrls=new Set();
  const tabs=[["upload","本地上传"],["library","选择资产图"],["ai","AI 生成"]];
  modal("本场景多机位九宫格",`<form id="scene-grid-form"><p class="modal-copy">${esc(scene.name)} · 保存后，引用此场景的分镜共享这组机位。${scene.grid?"更换后，原来指定的主机位会恢复为自动。":""}</p>
    <div class="tabs grid-source-tabs">${tabs.map(([key,label])=>`<button type="button" data-grid-source="${key}">${label}</button>`).join("")}</div>
    <div data-grid-inputs>${field("图片形式",'<select name="layout"><option value="sheet">一张排好的 3×3 拼图</option><option value="photos">九张独立机位照片</option></select>')}
    <div data-upload>${field("选择图片",'<input type="file" name="photos" accept="image/jpeg,image/png,image/webp">')}</div>
    <div data-library hidden><input type="search" name="search" placeholder="搜索资产名称或类别" aria-label="搜索资产图"><div class="grid-asset-picker" data-picker></div></div>
    <div data-order></div><p class="hint" data-count aria-live="polite"></p></div>
    <div data-ai hidden><p class="hint">千问会参考当前场景原图，绘制同一空间的九个角度。生成使用百炼套餐额度，预览确认后采用。</p>
    ${scene.views?.length?field("补充参考机位",`<select name="source"><option value="base">只用场景原图</option>${scene.views.map(v=>`<option value="${esc(v.id)}">${esc(v.name)}</option>`).join("")}</select>`):""}
    ${field("场景与机位要求（可选）",'<textarea name="notes" rows="3" maxlength="2000" placeholder="例如，落地窗在长桌左侧，反打时保留窗与门的相对位置"></textarea>')}</div>
    </form>`,button("close","取消")+button("stage-save-grid","保存九宫格","accent","check"));
  const form=document.querySelector("#scene-grid-form"),f=form.elements;
  const submit=form.closest("dialog").querySelector('[data-do="stage-save-grid"]');
  let source="upload",swap=null;
  const many=()=>f.layout.value==="photos";
  const resetError=()=>{form.closest("dialog").querySelector(".modal-error").textContent=""};
  const issue=msg=>{form.closest("dialog").querySelector(".modal-error").textContent=msg};
  form.dispose=()=>{for(const u of objectUrls)URL.revokeObjectURL(u);objectUrls.clear()};
  function draw(){
    const ai=source==="ai",items=selections[source]||[],limit=many()?9:1;
    for(const b of form.querySelectorAll("[data-grid-source]"))b.setAttribute("aria-pressed",String(source===b.dataset.gridSource));
    form.querySelector("[data-grid-inputs]").hidden=ai;form.querySelector("[data-ai]").hidden=!ai;
    form.querySelector("[data-upload]").hidden=source!=="upload";form.querySelector("[data-library]").hidden=source!=="library";
    f.photos.multiple=many();submit.textContent=ai?"生成九宫格草案":"保存九宫格";submit.disabled=!ai&&items.length!==limit;
    if(ai)return;
    const order=form.querySelector("[data-order]");
    if(many()){
      order.innerHTML=`<div class="scene-grid-cells">${Array.from({length:9},(_,i)=>`<button type="button" class="grid-cell" data-swap="${i}" aria-pressed="${swap===i}" aria-label="调整第 ${i+1} 格" ${items[i]?"":"disabled"}>${items[i]?`<img src="${esc(items[i].src)}" alt="${esc(items[i].name)}">`:""}<b>${i+1}</b></button>`).join("")}</div>`;
      if(swap!==null)order.insertAdjacentHTML("beforeend",`<button type="button" class="text-btn" data-drop>移除第 ${swap+1} 格照片</button>`);
    }else order.innerHTML=items[0]?sheetPreview(items[0].src,esc):"";
    form.querySelector("[data-count]").textContent=many()?`已选 ${items.length}/9 张。编号从左到右、从上到下，依次点两格可交换位置。`:"九个机位按三行三列等分读取。";
    if(source==="library"){
      const categories={character:"人物",scene:"场景",prop:"道具"},term=f.search.value.trim().toLowerCase();
      const cards=candidates.filter(a=>(a.name+(categories[a.category]||"")).toLowerCase().includes(term));
      form.querySelector("[data-picker]").innerHTML=cards.map(a=>{
        const index=items.findIndex(v=>v.id===a.id);
        return `<button type="button" data-pick="${esc(a.id)}" aria-pressed="${index>=0}"><img src="${url(a.file)}" alt="" loading="lazy"><span>${index>=0?(index+1)+" · ":""}${a.id===scene.id?"当前场景 · ":""}${esc(a.name)}</span></button>`;
      }).join("")||'<p class="hint">没有匹配的资产图。</p>';
    }
  }
  form.onclick=e=>{
    const b=e.target.closest("button");if(!b)return;
    resetError();
    if(b.dataset.gridSource){source=b.dataset.gridSource;swap=null}
    else if(b.dataset.pick){
      const list=selections.library,i=list.findIndex(a=>a.id===b.dataset.pick),a=candidates.find(v=>v.id===b.dataset.pick);
      if(i>=0)list.splice(i,1);
      else if(!many()||list.length<9){if(!many())list.length=0;list.push({id:a.id,name:a.name,src:url(a.file)})}
      else return issue("已选满九张，先取消一张再更换。");
      swap=null;
    }else if(b.hasAttribute("data-drop")&&swap!==null){
      const [removed]=selections[source].splice(swap,1);
      if(objectUrls.delete(removed.src))URL.revokeObjectURL(removed.src);
      swap=null;
    }else if(b.hasAttribute("data-swap")){
      const i=Number(b.dataset.swap),list=selections[source];
      if(swap===null)swap=i;else{[list[swap],list[i]]=[list[i],list[swap]];swap=null}
    }
    draw();
  };
  f.layout.onchange=()=>{form.dispose();selections.upload=[];selections.library=[];f.photos.value="";swap=null;resetError();draw()};
  f.search.oninput=draw;
  f.photos.onchange=()=>{
    const files=[...f.photos.files];f.photos.value="";if(!files.length)return;
    let list=selections.upload;
    if(!many()||files.length===9){list=[]}
    if(list.length+files.length>(many()?9:1))return issue("请一次选择九张照片，或分次补足九张。");
    if(list!==selections.upload)form.dispose();
    selections.upload=list;
    for(const file of files){const src=URL.createObjectURL(file);objectUrls.add(src);list.push({file,src,name:file.name})}
    swap=null;resetError();draw();
  };
  form.save=async()=>{
    if(!current(ctx,form))return;
    const grid=scene.grid?.id||"",path="/api/projects/"+p.id;
    if(source==="ai"){
      const job=await api(path+"/jobs","POST",{kind:"scene_grid",shot:s.id,revision:ctx.revision,sceneGrid:{
        scene:scene.id,grid,notes:f.notes.value.trim(),source:f.source?.value||"base"}});
      if(current(ctx,form)){close();await openJob(job)}
      return;
    }
    const items=selections[source];if(items.length!==(many()?9:1))return;
    const body=new FormData();
    for(const [k,v] of Object.entries({scene:scene.id,grid,revision:ctx.revision,mode:(source==="library"?"asset-":"")+f.layout.value}))body.append(k,v);
    for(const item of items){if(source==="upload")body.append("images",item.file);else body.append("assetIds",item.id)}
    const result=await api(path+"/shots/"+s.id+"/scene-grid","PUT",body);
    if(current(ctx,form)){close();update(result);toast("九宫格已用于此场景")}
  };
  draw();
}
