const facings=["面向镜头","背向镜头","向左","向右","向左前方","向右前方","向左后方","向右后方"];
const statuses={unchecked:"待检查",missing:"需补机位",covered:"已覆盖",none:"未选场景"};
const angles=scene=>[{id:"base",name:"原始机位",file:scene.file},...(scene.views||[])];

export function extraSceneRefs(project,shot){
  const info=project.stageState?.[shot.id],refs=[];
  for(const id of info?.scenes||[]){
    const scene=project.shotAssets[id],keys=new Set();
    const rows=info.rows.filter(r=>r.scene===id),marks=info.marks.filter(m=>m.scene===id);
    if((rows.length||marks.length)&&!shot.assetIds.includes(id))keys.add("base");
    for(const row of rows)for(const key of row.views)if(key!=="base")keys.add(key);
    for(const m of marks)if(m.view!=="base")keys.add(m.view);
    for(const key of keys){
      const view=angles(scene).find(v=>v.id===key);
      if(view)refs.push({file:view.file,name:key==="base"?"场景 · "+scene.name:scene.name+" · "+view.name});
    }
  }
  return refs;
}

export function createStaging({esc,url,button,field,modal,close,api,toast,project,shot,update,openJob}){
  const attr=(name,value)=>`data-${name}="${esc(value)}"`;
  const opt=(key,label)=>`<option value="${esc(key)}">${esc(label)}</option>`;
  function panel(p,s,group){
    const info=p.stageState?.[s.id];
    if(!info)return '<section class="stage-section"><h3>场景与机位</h3><p class="hint">先在本镜选择场景资产图，即可检查拍摄角度、标记人物站位。</p>'+button("asset-pick","选择资产图","light","image")+'</section>';
    const siblings=group.shotIds.map(id=>p.shots.find(x=>x.id===id));
    const overview=siblings.map((x,i)=>{
      const status=p.stageState[x.id]?.status||"none";
      return `<button type="button" class="stage-status" data-status="${status}" data-do="stage-goto" ${attr("shot",x.id)} aria-current="${x.id===s.id}" title="${esc(x.title)}">镜 ${i+1} · ${statuses[status]}</button>`;
    }).join("");
    const cards=info.scenes.map(id=>{
      const a=p.shotAssets[id],row=info.rows.find(r=>r.scene===id),views=angles(a);
      const scope=attr("scene",id),marks=info.marks.filter(m=>m.scene===id);
      const used=(row?.views||[]).map(id=>views.find(v=>v.id===id)?.name).filter(Boolean);
      const gaps=(row?.missing||[]).map(g=>`<div class="stage-gap"><strong>缺图 · ${esc(g)}</strong><div>${button("stage-view","补充机位图","light","image",scope+" "+attr("gap",g))}</div></div>`).join("");
      const blocking=marks.map(m=>`${p.shotAssets[m.character].name} · ${views.find(v=>v.id===m.view)?.name} · ${m.facing}`).join(" / ");
      return `<section class="stage-section" ${scope}><div class="stage-scene"><img src="${url(a.file)}" alt=""><div><h3>${esc(a.name)}</h3><small>${s.assetIds.includes(id)?"本镜场景":"沿用片段场景"} · ${views.length} 个机位</small></div></div>
        ${row?`<p class="stage-reason">${esc(row.reason)}</p>`:""}${used.length?`<p class="hint">拍摄参考 · ${esc(used.join("、"))}</p>`:""}${gaps}
        ${row?.alternative?button("stage-camera","预览备选运镜","text-btn","",scope):""}
        ${field("站位参考机位",`<select data-stage-angle>${views.map(v=>opt(v.id,v.name)).join("")}</select>`)}
        ${blocking?`<p class="hint">${esc(blocking)}</p>`:""}
        ${row?.projections?.length?'<p class="hint">AI 已推算其他机位的落点，打开对应机位可预览并采用。</p>':""}
        <div class="stage-actions">${button("stage-mark","标记人物站位","light","pencil",scope)}${button("stage-view","添加机位图","subtle","plus",scope)}</div></section>`;
    }).join("");
    return `<section class="stage-section"><div class="field-title"><h3>片段 ${group.number} · 机位检查</h3></div><div class="stage-statuses">${overview}</div>
      <p class="hint">结合剧本逐镜核对场景图，检查运镜途中会露出的区域。</p>${button("stage-check","AI 检查本段机位","light wide","spark")}</section>${cards}`;
  }

  function context(el){
    const p=project(),s=shot(),scene=p.shotAssets[el.dataset.scene];
    if(!scene||!p.stageState[s.id]?.scenes.includes(scene.id))throw Error("本镜场景已改变，请重新选择。");
    const selected=el.closest(".stage-section")?.querySelector("[data-stage-angle]")?.value||"base";
    return {p,s,scene,view:angles(scene).find(v=>v.id===selected),revision:p.revision};
  }
  const current=(ctx,form)=>project()?.id===ctx.p.id&&shot()?.id===ctx.s.id&&!!form.closest("dialog[open]");
  const path=ctx=>"/api/projects/"+ctx.p.id+"/shots/"+ctx.s.id;
  function markerEditor(ctx){
    const {p,s,scene,view}=ctx,key=scene.id+"/"+view.id;
    const group=p.segments.find(g=>g.shotIds.includes(s.id)),siblings=p.shots.filter(x=>group.shotIds.includes(x.id));
    const cast=ids=>[...new Set(ids)].map(id=>p.shotAssets[id]).filter(a=>a?.category==="character");
    const all=cast(siblings.flatMap(x=>x.assetIds)),own=cast(s.assetIds);
    if(!all.length){
      modal("标记人物站位",'<p class="modal-copy">先为分镜选择出场人物，再在场景图上标记脚下落点。</p>',button("asset-pick","选择分镜资产图","accent","image"));
      return;
    }
    const defaults=siblings.reduce((list,x)=>x.segmentBlocking?.[key]??list,[]);
    const scoped=Object.hasOwn(s.shotBlocking||{},key);
    const drafts={segment:structuredClone(defaults),shot:structuredClone((s.shotBlocking?.[key]??defaults).filter(m=>own.some(a=>a.id===m.character)))};
    modal("标记人物站位",`<form id="blocking-editor"><p class="hint">${esc(scene.name)} · ${esc(view.name)} · 片段 ${group.number}</p>
      <div class="field-grid">${field("应用范围",`<select name="scope">${opt("segment","本片段默认站位")}${own.length?opt("shot","仅当前分镜"):""}</select>`)}
      ${field("出场人物",'<select name="character"></select>')}</div>
      <p class="hint">选中人物后，点击脚下落点。拖动图钉可微调，也可用方向键逐步移动。</p>
      <div class="blocking-frame"><div class="blocking-map" tabindex="0" role="group" aria-label="在场景图上标记人物脚下位置">
      <img src="${url(view.file)}" draggable="false" alt="${esc(scene.name+" · "+view.name)}"><div class="blocking-pins"></div></div></div>
      <div class="field-grid">${field("标记位置",`<select name="point">${opt("start","起点 / 站位")}${opt("end","走位终点")}</select>`)}
      ${field("人物朝向",`<select name="facing">${facings.map(f=>opt(f,f)).join("")}</select>`)}</div>
      ${field("空间参照（选填）",'<input name="anchor" maxlength="200" placeholder="如：面对机库大门，站在黄线内侧">')}
      <p class="hint" data-position aria-live="polite"></p><div class="stage-actions"><button type="button" class="text-btn" data-use-projection hidden>采用 AI 落点建议</button><button type="button" class="text-btn" data-remove-mark>移除此标记</button>
      ${scoped?'<button type="button" class="text-btn" data-inherit>恢复片段站位</button>':""}</div></form>`,
      button("close","取消","light")+button("stage-save-marks","保存站位","accent","check"));
    const form=document.querySelector("#blocking-editor"),f=form.elements,map=form.querySelector(".blocking-map");
    f.scope.value=scoped&&own.length?"shot":"segment";
    let activePointer=null, removeOverride=false;
    const list=()=>drafts[f.scope.value],selected=()=>list().find(m=>m.character===f.character.value);
    const suggested=()=>p.stageState[s.id].rows.find(r=>r.scene===scene.id)?.projections.find(m=>m.view===view.id&&m.character===f.character.value);
    function renderPins(){
      const pins=[];
      for(const m of list()){
        const label=p.shotAssets[m.character]?.name||"",active=m.character===f.character.value;
        for(const [side,pt] of [["start",m],["end",m.end]])if(pt)pins.push(`<span class="blocking-pin ${active?"active":""}" data-point="${side}" ${attr("character",m.character)} style="left:${pt.x*100}%;top:${pt.y*100}%"><span>${esc(label)}${side==="end"?" · 终":""}</span></span>`);
      }
      map.querySelector(".blocking-pins").innerHTML=pins.join("");
      const m=selected(),pt=f.point.value==="end"?m?.end:m;
      const rec=suggested(),label=pt?`从左 ${Math.round(pt.x*100)}% · 从上 ${Math.round(pt.y*100)}%`:"尚未标记，点击图中地面设置。";
      form.querySelector("[data-position]").textContent=label+(rec?`　AI 建议落点：从左 ${Math.round(rec.x*100)}%、从上 ${Math.round(rec.y*100)}% · ${rec.anchor||rec.facing}`:"");
      form.querySelector("[data-use-projection]").hidden=!rec;
      form.querySelector("[data-remove-mark]").disabled=!pt;
    }
    function selectPerson(){
      const m=selected();f.facing.value=m?.facing||facings[0];f.anchor.value=m?.anchor||"";renderPins();
    }
    function changeScope(){
      const people=f.scope.value==="segment"?all:own,prev=f.character.value;
      f.character.innerHTML=people.map(a=>opt(a.id,a.name)).join("");
      if(people.some(a=>a.id===prev))f.character.value=prev;
      selectPerson();
    }
    function setPoint(x,y){
      const pt={x:Math.min(1,Math.max(0,x)),y:Math.min(1,Math.max(0,y))};
      let m=selected();
      if(!m){
        if(f.point.value==="end"){toast("请先在图上标记起点");return}
        m={character:f.character.value,anchor:f.anchor.value,facing:f.facing.value,...pt};list().push(m);
      }else if(f.point.value==="end")m.end=pt;
      else Object.assign(m,pt);
      renderPins();
    }
    function place(e){
      const r=map.querySelector("img").getBoundingClientRect();
      if(r.width&&r.height)setPoint((e.clientX-r.left)/r.width,(e.clientY-r.top)/r.height);
    }
    map.onpointerdown=e=>{
      if(e.button!==0||!map.querySelector("img").naturalWidth)return;
      const pin=e.target.closest("[data-character]");
      if(pin){f.character.value=pin.dataset.character;f.point.value=pin.dataset.point;selectPerson()}
      activePointer=e.pointerId;map.setPointerCapture(e.pointerId);map.focus();if(!pin)place(e);e.preventDefault();
    };
    map.onpointermove=e=>{if(e.pointerId===activePointer)place(e)};
    map.onlostpointercapture=()=>{activePointer=null};
    map.onkeydown=e=>{
      const shift={ArrowLeft:[-.01,0],ArrowRight:[.01,0],ArrowUp:[0,-.01],ArrowDown:[0,.01]}[e.key];if(!shift)return;
      const m=selected(),pos=(f.point.value==="end"?m?.end:m)||m||{x:.5,y:.5};
      e.preventDefault();setPoint(pos.x+shift[0],pos.y+shift[1]);
    };
    f.scope.onchange=changeScope;f.character.onchange=selectPerson;f.point.onchange=renderPins;
    f.facing.onchange=()=>{if(selected())selected().facing=f.facing.value};
    f.anchor.oninput=()=>{if(selected())selected().anchor=f.anchor.value};
    form.querySelector("[data-use-projection]").onclick=()=>{
      const m=suggested();if(!m)return;
      f.point.value="start";setPoint(m.x,m.y);Object.assign(selected(),{facing:m.facing,anchor:m.anchor});selectPerson();
    };
    form.querySelector("[data-remove-mark]").onclick=()=>{
      const m=selected();if(!m)return;
      if(f.point.value==="end")delete m.end;else list().splice(list().indexOf(m),1);selectPerson();
    };
    const inherit=form.querySelector("[data-inherit]");
    if(inherit)inherit.onclick=()=>{removeOverride=true;document.querySelector('[data-do="stage-save-marks"]').click()};
    form.save=async()=>{
      if(!current(ctx,form))return;
      const result=await api(path(ctx)+"/blocking","PUT",{scene:scene.id,view:view.id,revision:ctx.revision,scope:removeOverride?"inherit":f.scope.value,marks:list()});
      if(current(ctx,form)){close();update(result);toast("人物站位已保存")}
    };
    changeScope();
  }

  function viewEditor(ctx,gap,notes=""){
    const {scene,view,p,s}=ctx;
    modal("补充场景机位图",`<form id="scene-view-editor"><p class="hint">${esc(scene.name)} · 以已确认的机位为参考</p>
      ${field("参考机位",`<select name="source">${angles(scene).map(v=>opt(v.id,v.name)).join("")}</select>`)}
      <div class="scene-compare"><figure><img data-base alt="已有机位"><figcaption>已有机位</figcaption></figure><figure data-candidate hidden><img alt="待导入机位"><figcaption>待确认机位</figcaption></figure></div>
      ${field("新机位名称",`<input name="angle" maxlength="100" required placeholder="如：从大门外反拍机库" value="${esc(gap)}">`)}
      ${field("补图方式",`<select name="mode">${opt("ai","AI 根据场景图补绘")}${opt("upload","上传已有机位图")}</select>`)}
      <div data-ai>${field("画外空间设定（选填）",`<textarea name="notes" rows="3" maxlength="2000" placeholder="说明这个角度应该看到的布局、固定物件或光线">${esc(notes)}</textarea>`)}
      <p class="hint">千问会读取原场景图。生成后可对照预览，再决定是否加入场景。</p></div>
      <div data-local hidden>${field("机位图片",'<input name="file" type="file" accept="image/jpeg,image/png,image/webp">')}</div></form>`,
      button("close","取消","light")+button("stage-submit-view","生成机位图","accent","image"));
    const form=document.querySelector("#scene-view-editor"),f=form.elements,submit=document.querySelector('[data-do="stage-submit-view"]');
    f.source.value=view.id;
    const preview=()=>{form.querySelector("[data-base]").src=url(angles(scene).find(v=>v.id===f.source.value).file)};
    f.source.onchange=preview;preview();
    f.mode.onchange=()=>{
      const local=f.mode.value==="upload";
      form.querySelector("[data-ai]").hidden=local;form.querySelector("[data-local]").hidden=!local;
      form.querySelector("[data-candidate]").hidden=!local||!f.file.files.length;
      submit.textContent=local?"确认导入机位图":"生成机位图";
    };
    f.file.onchange=()=>{
      const file=f.file.files[0],fig=form.querySelector("[data-candidate]");
      fig.hidden=true;if(!file)return;
      const reader=new FileReader();reader.onload=()=>{if(f.file.files[0]===file){fig.querySelector("img").src=reader.result;fig.hidden=false}};reader.readAsDataURL(file);
      if(!f.angle.value)f.angle.value=file.name.replace(/\.[^.]+$/,"").slice(0,100);
    };
    form.save=async()=>{
      if(!current(ctx,form)||!form.reportValidity())return;
      const data={scene:scene.id,source:f.source.value,name:f.angle.value.trim(),notes:f.notes.value.trim()};
      if(f.mode.value==="ai"){
        const job=await api("/api/projects/"+p.id+"/jobs","POST",{kind:"scene_view",shot:s.id,revision:ctx.revision,sceneView:data});
        if(current(ctx,form)){close();await openJob(job)}
      }else{
        if(!f.file.files.length)throw Error("请选择机位图片。");
        const body=new FormData();for(const [k,v] of Object.entries(data))body.append(k,v);
        body.append("file",f.file.files[0]);body.append("revision",ctx.revision);
        const result=await api(path(ctx)+"/scene-views","POST",body);
        if(current(ctx,form)){close();update(result);toast("机位图已加入场景，可以重新检查本段")}
      }
    };
  }
  function alternative(ctx){
    const {p,s,scene}=ctx,alt=p.stageState[s.id].rows.find(r=>r.scene===scene.id)?.alternative;
    if(!alt)throw Error("本镜机位方案已更新。");
    const fields={camera:"景别与运镜",visual:"画面描述",prompt:"万相提示词"};
    modal("预览备选运镜",`<form id="stage-camera-form"><p class="hint">按已有机位重排本镜。采用后可重新检查片段。</p>${Object.entries(fields).map(([k,label])=>field(label,`<textarea name="${k}" maxlength="12000" rows="3">${esc(alt[k])}</textarea>`)).join("")}</form>`,
      button("close","取消","light")+button("stage-save-camera","采用运镜","accent","check"));
    const form=document.querySelector("#stage-camera-form");
    form.save=async()=>{
      if(!current(ctx,form))return;
      const data=Object.fromEntries(new FormData(form));
      const result=await api(path(ctx),"PATCH",{...data,revision:ctx.revision});
      if(current(ctx,form)){close();update(result);toast("已采用运镜，可以重新检查本段")}
    };
  }
  async function handle(action,el){
    if(action==="stage-save-marks"||action==="stage-submit-view"||action==="stage-save-camera")return el.closest("dialog").querySelector("form")?.save();
    if(action==="stage-check"){
      const p=project(),s=shot();
      const job=await api("/api/projects/"+p.id+"/jobs","POST",{kind:"scene_check",shot:s.id,revision:p.revision});
      if(project()?.id===p.id&&shot()?.id===s.id)await openJob(job);
      return;
    }
    const ctx=context(el);
    if(action==="stage-mark")return markerEditor(ctx);
    if(action==="stage-view")return viewEditor(ctx,el.dataset.gap||"");
    if(action==="stage-camera")return alternative(ctx);
  }
  function review(job,data){
    const p=project(),s=p.shots.find(x=>x.id===job.shot);
    const original=p.shotAssets[data.scene];
    const img=(src,label)=>`<figure><img src="${src}" alt="${esc(label)}"><figcaption>${esc(label)}</figcaption></figure>`;
    modal("确认场景机位图",`<p class="modal-copy">${esc(data.sceneName)} · ${esc(data.name)}</p><div class="scene-compare">${original?img(url(original.file),"原始机位"):""}${img("/api/jobs/"+job.id+"/scene-preview?v="+encodeURIComponent(data.sourceDigest),data.name)}</div>`,
      button("close","返回","light")+(s&&original?button("stage-revise","调整后补绘","light","pencil",attr("id",job.id)):"")+
      button("adopt","确认加入场景","accent","check",`data-id="${job.id}" ${attr("project",p.id)} ${attr("shot",s?.id||"")} ${attr("digest",data.sourceDigest)} data-scene-adopt`));
  }
  function revise(data){
    const p=project(),s=shot(),scene=p.shotAssets[data.scene];
    if(!p.stageState[s.id]?.scenes.includes(data.scene))throw Error("本镜已更换场景，请从当前场景添加机位图。");
    const view=angles(scene).find(v=>v.id===data.source)||angles(scene)[0];
    viewEditor({p,s,scene,view,revision:p.revision},data.name,data.notes);
  }
  return {panel,handle,review,revise};
}
