import {gridEditor,gridPanel,sheetPreview} from "./scene-grid.js";

const facings=["面向镜头","背向镜头","向左","向右","向左前方","向右前方","向左后方","向右后方"];
const angles=scene=>[{id:"base",name:"原始机位",file:scene.file},...(scene.views||[]),...(scene.grid?.cells||[])];

function blockingScenes(project,shot){
  const ids=project.stageState?.[shot.id]?.scenes||[];
  if(ids.length)return ids.map(id=>project.shotAssets[id]);
  return shot.reference?[{id:shot.reference,file:shot.reference,name:"本镜参考图"}]:[];
}

export function blockingPreview(project,shots,{esc,url}){
  const layouts=new Map();
  for(const shot of shots){
    const marks=project.stageState?.[shot.id]?.marks||[];
    for(const scene of blockingScenes(project,shot)){
      const points=marks.filter(m=>m.scene===scene.id);
      if(!points.length)continue;
      const key=JSON.stringify([scene.id,points]);
      if(!layouts.has(key))layouts.set(key,{scene,points,shots:[]});
      layouts.get(key).shots.push(project.shots.indexOf(shot)+1);
    }
  }
  if(!layouts.size)return "";
  const views=Array.from(layouts.values(),({scene,points,shots:numbers})=>{
    const pins=points.map(mark=>{
      const name=project.shotAssets[mark.character].name;
      const pin=(point,side,label)=>`<span class="blocking-pin" data-point="${side}" style="left:${point.x*100}%;top:${point.y*100}%"><span>${esc(label)}</span></span>`;
      return [pin(mark,"start",name),mark.end?pin(mark.end,"end",name+" · 终"):""].join("");
    }).join("");
    return `<figure><figcaption>${esc(scene.name)} · 镜头 ${numbers.join("、")}</figcaption><div class="blocking-frame"><div class="blocking-map"><img src="${url(scene.file)}" loading="lazy" alt="${esc(scene.name+"站位预览")}"><div class="blocking-pins">${pins}</div></div></div></figure>`;
  });
  return `<details class="blocking-preview"><summary>查看本次人物站位</summary>${views.join("")}</details><p class="hint">生成时会附上站位图，并按标记调整拍摄提示词。</p>`;
}

export function gridVersions(project,shots){
  const versions={};
  for(const s of shots)for(const id of project.stageState?.[s.id]?.scenes||[]){
    const grid=project.shotAssets[id]?.grid;
    if(grid)versions[id]=grid.id;
  }
  return versions;
}

export function extraSceneRefs(project,shot){
  const info=project.stageState?.[shot.id],refs=[];
  for(const id of info?.scenes||[]){
    const scene=project.shotAssets[id],keys=new Set();
    const rows=info.rows.filter(r=>r.scene===id),marks=info.marks.filter(m=>m.scene===id);
    if((scene.grid||rows.length||marks.length)&&!shot.assetIds.includes(id))refs.push({file:scene.file,name:"场景 · "+scene.name});
    if(scene.grid){
      if(scene.grid.file!==scene.file)refs.push({file:scene.grid.file,name:scene.name+" · 多机位九宫格"});
      const chosen=scene.grid.cells.find(c=>c.id===shot.sceneAngles?.[id]);
      if(chosen)keys.add(chosen.id);
    }
    for(const row of rows)for(const key of row.views)if(key!=="base")keys.add(key);
    for(const key of keys){
      const view=angles(scene).find(v=>v.id===key);
      if(view)refs.push({file:view.file,name:scene.name+" · "+view.name});
    }
  }
  return refs;
}

export function createStaging({esc,url,button,field,modal,close,api,toast,project,shot,update,openJob}){
  const attr=(name,value)=>`data-${name}="${esc(value)}"`;
  const opt=(key,label)=>`<option value="${esc(key)}">${esc(label)}</option>`;
  function panel(p,s){
    const scenes=blockingScenes(p,s),marks=p.stageState?.[s.id]?.marks||[];
    if(!scenes.length)return '<section class="stage-section"><h3>人物站位</h3><p class="hint">选择场景资产图，或上传本镜的场景照片。</p><div class="stage-actions">'+button("asset-pick","选择场景资产图","light","image")+button("ref","上传参考图","subtle","plus")+'</div></section>';
    return scenes.map(scene=>{
      const local=scene.id===s.reference,scope=attr("scene",scene.id);
      const names=marks.filter(m=>m.scene===scene.id).map(m=>p.shotAssets[m.character].name);
      const caption=local?"本地参考图":s.assetIds.includes(scene.id)?"本镜场景":"沿用片段场景";
      return `<section class="stage-section" ${scope}>
        <button type="button" class="stage-scene" data-do="stage-mark" ${scope} aria-label="${esc("在"+scene.name+"上标记人物站位")}">
          <img src="${url(scene.file)}" alt=""><span class="stage-scene-name"><strong>${esc(scene.name)}</strong><small>${caption}</small></span><span class="button light">标记人物站位</span></button>
        ${names.length?`<p class="hint">已标记 · ${esc(names.join("、"))}。生成时自动附上站位图。</p>`:""}
        ${local?"":gridPanel(scene,s,{esc,url,button})}</section>`;
    }).join("");
  }
  function context(el){
    const p=project(),s=shot(),scene=blockingScenes(p,s).find(a=>a.id===el.dataset.scene);
    if(!scene)throw Error("本镜场景已改变，请重新选择。");
    return {p,s,scene,revision:p.revision};
  }
  const current=(ctx,form)=>project()?.id===ctx.p.id&&shot()?.id===ctx.s.id&&!!form.closest("dialog[open]");
  const path=ctx=>"/api/projects/"+ctx.p.id+"/shots/"+ctx.s.id;
  function markerEditor(ctx){
    const {p,s,scene}=ctx,key=scene.id+"/base",local=scene.id===s.reference;
    const group=p.segments.find(g=>g.shotIds.includes(s.id)),siblings=p.shots.filter(x=>group.shotIds.includes(x.id));
    const cast=ids=>[...new Set(ids)].map(id=>p.shotAssets[id]).filter(a=>a?.category==="character");
    const own=cast(s.assetIds),all=local?own:cast(siblings.flatMap(x=>x.assetIds));
    if(!all.length){
      modal("标记人物站位",'<p class="modal-copy">先为分镜选择出场人物，再在场景图上标记脚下落点。</p>',button("asset-pick","选择分镜资产图","accent","image"));
      return;
    }
    const defaults=local?[]:siblings.reduce((list,x)=>x.segmentBlocking?.[key]??list,[]).filter(m=>all.some(a=>a.id===m.character));
    const scoped=Object.hasOwn(s.shotBlocking||{},key);
    const drafts={segment:structuredClone(defaults),shot:structuredClone((s.shotBlocking?.[key]??defaults).filter(m=>own.some(a=>a.id===m.character)))};
    const scopeField=local?'<input type="hidden" name="scope" value="shot">':field("应用范围",`<select name="scope">${opt("segment","本片段默认站位")}${own.length?opt("shot","仅当前分镜"):""}</select>`);
    modal("标记人物站位",`<form id="blocking-editor"><p class="hint">${esc(scene.name)} · 片段 ${group.number}</p>
      <div class="${local?"":"field-grid"}">${field("出场人物",'<select name="character"></select>')}${scopeField}</div>
      <p class="hint">选好人物，在原图上点击人物脚下的位置。拖动标记可微调。</p>
      <div class="blocking-frame"><div class="blocking-map" tabindex="0" role="group" aria-label="在场景图上标记人物脚下位置">
      <img src="${url(scene.file)}" draggable="false" alt="${esc(scene.name+"原图")}"><div class="blocking-pins"></div></div></div>
      <p class="hint" data-position aria-live="polite"></p>
      <details class="blocking-options"><summary>朝向与走位（选填）</summary>
      <div class="field-grid">${field("标记位置",`<select name="point">${opt("start","起点 / 站位")}${opt("end","走位终点")}</select>`)}
      ${field("人物朝向",`<select name="facing">${opt("","随镜头安排")}${facings.map(f=>opt(f,f)).join("")}</select>`)}</div>
      ${field("空间参照",'<input name="anchor" maxlength="200" placeholder="如：站在大门右侧的黄线内">')}</details>
      <div class="stage-actions"><button type="button" class="text-btn" data-remove-mark>移除此标记</button>
      ${scoped&&!local?'<button type="button" class="text-btn" data-inherit>恢复片段站位</button>':""}</div></form>`,
      button("close","取消","light")+button("stage-save-marks","保存站位","accent","check"));
    const form=document.querySelector("#blocking-editor"),f=form.elements,map=form.querySelector(".blocking-map");
    f.scope.value=local||(scoped&&own.length)?"shot":"segment";
    let activePointer=null, removeOverride=false;
    const list=()=>drafts[f.scope.value],selected=()=>list().find(m=>m.character===f.character.value);
    function renderPins(){
      const pins=[];
      for(const m of list()){
        const label=p.shotAssets[m.character]?.name||"",active=m.character===f.character.value;
        for(const [side,pt] of [["start",m],["end",m.end]])if(pt)pins.push(`<span class="blocking-pin ${active?"active":""}" data-point="${side}" ${attr("character",m.character)} style="left:${pt.x*100}%;top:${pt.y*100}%"><span>${esc(label)}${side==="end"?" · 终":""}</span></span>`);
      }
      map.querySelector(".blocking-pins").innerHTML=pins.join("");
      const m=selected(),pt=f.point.value==="end"?m?.end:m;
      form.querySelector("[data-position]").textContent=pt?`从左 ${Math.round(pt.x*100)}% · 从上 ${Math.round(pt.y*100)}%`:"";
      form.querySelector("[data-remove-mark]").disabled=!pt;
    }
    function selectPerson(){
      const m=selected();f.facing.value=m?.facing||"";f.anchor.value=m?.anchor||"";renderPins();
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
      if(e.button!==0||activePointer!==null||!map.querySelector("img").naturalWidth)return;
      const pin=e.target.closest("[data-character]");
      if(pin){
        f.character.value=pin.dataset.character;f.point.value=pin.dataset.point;
        if(f.point.value==="end")form.querySelector("details").open=true;
        selectPerson();
      }
      activePointer=e.pointerId;map.setPointerCapture(e.pointerId);
      map.focus({preventScroll:true});if(!pin)place(e);e.preventDefault();
    };
    map.onpointermove=e=>{if(e.pointerId===activePointer)place(e)};
    map.onlostpointercapture=()=>{activePointer=null};
    map.onkeydown=e=>{
      const shift={ArrowLeft:[-.01,0],ArrowRight:[.01,0],ArrowUp:[0,-.01],ArrowDown:[0,.01]}[e.key];if(!shift)return;
      const m=selected(),pos=(f.point.value==="end"?m?.end:m)||m||{x:.5,y:.5};
      e.preventDefault();setPoint(pos.x+shift[0],pos.y+shift[1]);
    };
    f.scope.onchange=changeScope;f.character.onchange=()=>{f.point.value="start";selectPerson()};f.point.onchange=renderPins;
    f.facing.onchange=()=>{if(selected())selected().facing=f.facing.value};
    f.anchor.oninput=()=>{if(selected())selected().anchor=f.anchor.value};
    form.querySelector("details").ontoggle=e=>{
      if(!e.currentTarget.open){f.point.value="start";renderPins()}
    };
    form.querySelector("[data-remove-mark]").onclick=()=>{
      const m=selected();if(!m)return;
      if(f.point.value==="end")delete m.end;else list().splice(list().indexOf(m),1);selectPerson();
    };
    const inherit=form.querySelector("[data-inherit]");
    if(inherit)inherit.onclick=()=>{removeOverride=true;document.querySelector('[data-do="stage-save-marks"]').click()};
    form.save=async()=>{
      if(!current(ctx,form))return;
      const result=await api(path(ctx)+"/blocking","PUT",{scene:scene.id,revision:ctx.revision,scope:removeOverride?"inherit":f.scope.value,marks:list()});
      if(current(ctx,form)){close();update(result);toast("人物站位已保存，下次生成时生效")}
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
        if(current(ctx,form)){close();update(result);toast("机位图已加入场景")}
      }
    };
  }
  async function handle(action,el){
    if(["stage-save-marks","stage-submit-view","stage-save-grid","stage-confirm-remove"].includes(action))return el.closest("dialog").querySelector("form")?.save();
    const ctx=context(el),{p,s,scene}=ctx;
    const active=()=>project()?.id===p.id&&shot()?.id===s.id;
    if(action==="stage-grid-edit"){
      const [fresh,assets]=await Promise.all([api("/api/projects/"+p.id),api("/api/assets")]);
      if(!active()||fresh.revision<project().revision)return;
      const freshScene=fresh.shotAssets[scene.id];
      if(fresh.revision!==ctx.revision||freshScene?.grid?.id!==scene.grid?.id)update(fresh);
      if(!fresh.stageState[s.id]?.scenes.includes(scene.id))throw Error("本镜已更换场景，请选择当前场景。");
      gridEditor({p:fresh,s,scene:freshScene,revision:fresh.revision},assets,{esc,url,modal,button,field,api,current,close,update,toast,openJob});
    }else if(action==="stage-angle"){
      const result=await api(path(ctx)+"/scene-angle","PUT",{scene:scene.id,grid:scene.grid.id,cell:el.dataset.cell||null,revision:ctx.revision});
      if(active())update(result);
    }else if(action==="stage-grid-remove"){
      modal("移除场景九宫格",`<form id="remove-grid"><p class="modal-copy">移除后，引用「${esc(scene.name)}」的分镜将使用其余参考图。</p></form>`,button("close","取消")+button("stage-confirm-remove","移除九宫格","danger","trash"));
      const form=document.querySelector("#remove-grid");
      form.save=async()=>{
        if(!current(ctx,form))return;
        const data=new FormData();for(const [k,v] of Object.entries({scene:scene.id,grid:scene.grid.id,revision:ctx.revision,mode:"remove"}))data.append(k,v);
        const result=await api(path(ctx)+"/scene-grid","PUT",data);
        if(current(ctx,form)){close();update(result);toast("已移除场景九宫格")}
      };
    }else if(action==="stage-mark")return markerEditor(ctx);
  }
  function review(job,data){
    const p=project(),s=p.shots.find(x=>x.id===job.shot);
    const original=p.shotAssets[data.scene];
    if(job.kind==="scene_grid"){
      const source=original?`<details class="grid-original"><summary>对照场景原图</summary><img src="${url(original.file)}" alt="${esc(data.sceneName)}原图"></details>`:"";
      modal("预览场景九宫格",`<p class="modal-copy">${esc(data.sceneName)} · 确认后将供引用此场景的分镜使用。</p>`+sheetPreview("/api/jobs/"+job.id+"/scene-preview?v="+encodeURIComponent(data.sourceDigest),esc)+source,
        button("close","返回")+button("adopt","确认使用九宫格","accent","check",`data-id="${job.id}" ${attr("project",p.id)} ${attr("shot",s?.id||"")} ${attr("digest",data.sourceDigest)} data-grid-adopt`));
      return;
    }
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
