const fps=24;
const seconds=frame=>frame==null?"":String(Number((frame/fps).toFixed(3)));
const asFrame=input=>input.value.trim()!==""&&Number.isFinite(input.valueAsNumber)?Math.round(input.valueAsNumber*fps):null;
const copyClips=rows=>rows.map(c=>({...c}));
const sameClips=(a,b)=>Array.isArray(b)&&a.length===b.length&&
  a.every((clip,i)=>["source","from","to","caption","reason"].every(key=>clip[key]===b[i][key]));

export function cutSettings(draft,esc,button){
  return `<details class="cut-settings" data-cut-settings ${draft.cutOpen?"open":""}><summary>AI 自动剪辑</summary>
    <div class="cut-parameters"><label class="field"><span>剪辑节奏</span><select name="cutPace">
    ${["自然叙事","紧凑快剪","舒缓留白"].map(v=>`<option ${draft.cutPace===v?"selected":""}>${v}</option>`).join("")}</select></label>
    <label class="field"><span>目标时长（秒）</span><input type="number" min="1" step="1" name="cutTarget" placeholder="AI 决定" value="${esc(draft.cutTarget??"")}"></label></div>
    <label class="field"><span>剪辑要求（选填）</span><input name="cutNotes" maxlength="2000" placeholder="例如：开头先给人物反应，结尾保留完整祝福" value="${esc(draft.cutNotes||"")}"></label>
    <p class="hint">DeepSeek 将参考所选视频的抽帧、转场位置、黑场、静音区间和剧本，选择片段和剪点。生成方案使用百炼套餐额度。</p>
    ${button("cut-start","生成剪辑方案","light","spark")}<span class="hint" data-cut-status role="status"></span></details>`;
}

export function editCut({plan,notice,fromDialogue,reload,format,modal,button,esc,url,save,submit,fail}){
  const openingClips=record=>copyClips((fromDialogue&&record.dialogueClips)||record.clips);
  let clips=openingClips(plan), generation=0, working=false;
  const sources=plan.sources;
  modal("AI 剪辑方案",`<form id="cut-editor"><p class="hint">${esc(format)}</p><div class="assembly-heading"><h3>${esc(plan.pace)}</h3><span data-cut-total></span></div>
    <div class="cut-toolbar"><strong data-cut-version></strong><button type="button" class="text-btn" data-cut-refresh>刷新方案</button>
      <button type="button" class="text-btn" data-cut-copy="dialogueClips" hidden>载入对话剪点</button>
      <button type="button" class="text-btn" data-cut-copy="manualClips" hidden>载入上次手动剪点</button></div>
    <p class="hint" data-cut-notice role="status" hidden></p>
    <div class="cut-monitor" data-monitor hidden></div>
    <div class="cut-toolbar"><button type="button" class="button light" data-cut-play>连播剪点</button><small class="hint">试看使用素材原声</small></div>
    <ol class="cut-list" data-cut-list></ol><div class="cut-add"><select aria-label="要加入的素材" data-cut-source>
      ${sources.map(s=>`<option value="${s.number}">${esc(s.title)} · V${s.version}</option>`).join("")}</select>
      <button type="button" class="button light" data-cut-add>添加片段</button></div><p class="hint" data-cut-validation role="status"></p></form>`,
    button("close","关闭","light")+'<button type="button" class="button light" data-cut-save>保存方案</button><button type="button" class="button accent" data-cut-export>导出剪辑成片</button>');
  const form=document.querySelector("#cut-editor"), dialog=form.closest("dialog");
  const list=form.querySelector("[data-cut-list]"), monitor=form.querySelector("[data-monitor]");
  const saveButton=dialog.querySelector("[data-cut-save]"), exportButton=dialog.querySelector("[data-cut-export]");
  function invalidate(){
    generation++;
    monitor.querySelector("video")?.pause();
    monitor.replaceChildren();monitor.hidden=true;
  }
  form.dispose=invalidate;
  function error(){
    if(!clips.length)return "请至少保留一个片段。";
    const spans=new Map();
    for(const [i,c] of clips.entries()){
      if(!Number.isInteger(c.from)||!Number.isInteger(c.to)||c.from<0||c.to<=c.from||c.to>sources[c.source-1].frames)
        return `第 ${i+1} 段的剪点需在素材时长内，且出点晚于入点。`;
      if(!spans.has(c.source))spans.set(c.source,[]);
      spans.get(c.source).push(c);
    }
    for(const rows of spans.values()){
      rows.sort((a,b)=>a.from-b.from);
      if(rows.some((c,i)=>i>0&&c.from<rows[i-1].to))return "同一素材的两个片段有重叠，请调整剪点。";
    }
    return "";
  }
  function status(message=""){
    const warning=error(), total=clips.reduce((n,c)=>n+Math.max(0,c.to-c.from),0);
    form.querySelector("[data-cut-total]").textContent=`${clips.length} 段 · ${seconds(total)} 秒${plan.target?" / 目标 "+plan.target+" 秒":""}`;
    const origin=sameClips(clips,plan.dialogueClips)?"对话剪点":sameClips(clips,plan.manualClips)?"手动剪点":sameClips(clips,plan.clips)?"已保存剪点":"手动调整";
    form.querySelector("[data-cut-version]").textContent=`方案 V${plan.version} · ${origin}`;
    for(const btn of form.querySelectorAll("[data-cut-copy]")){
      const saved=plan[btn.dataset.cutCopy];
      btn.hidden=!saved||sameClips(clips,saved);
    }
    const note=form.querySelector("[data-cut-notice]");
    note.textContent=notice||"";note.hidden=!notice;
    form.querySelector("[data-cut-validation]").textContent=warning||message;
    form.querySelector("[data-cut-play]").disabled=!!warning||working;
    saveButton.disabled=exportButton.disabled=!!warning||working;
  }
  function canReplace(){
    return [plan.clips,plan.dialogueClips,plan.manualClips].some(saved=>sameClips(clips,saved))
      ||window.confirm("载入方案会替换当前未保存的剪点，继续吗？");
  }
  function rows(){
    invalidate();
    list.innerHTML=clips.map((c,i)=>{
      const s=sources[c.source-1];
      return `<li data-index="${i}"><div class="cut-row-title"><strong>${String(i+1).padStart(2,"0")} · ${esc(s.title)}</strong><small>V${s.version} · 素材 ${seconds(s.frames)} 秒</small></div>
        ${c.reason?`<p class="hint">${esc(c.reason)}</p>`:""}<div class="cut-controls">
        ${[["from","入点"],["to","出点"]].map(([key,label])=>`<label>${label}（秒）<input type="number" step="any" min="0" max="${seconds(s.frames)}" data-bound="${key}" value="${seconds(c[key])}"></label>`).join("")}
        <button type="button" class="text-btn" data-op="play">试看</button>
        <button type="button" class="text-btn" data-op="up" aria-label="上移片段" ${i?"":"disabled"}>↑</button>
        <button type="button" class="text-btn" data-op="down" aria-label="下移片段" ${i===clips.length-1?"disabled":""}>↓</button>
        <button type="button" class="text-btn" data-op="remove">移除</button></div>
        <label class="field"><span>片段字幕</span><textarea rows="1" maxlength="12000" data-caption>${esc(c.caption)}</textarea></label></li>`;
    }).join("");status();
  }
  function play(index,sequence){
    if(error()){fail(Error(error()));return}
    invalidate();
    const token=generation;
    function segment(i){
      if(token!==generation||!form.closest("dialog[open]"))return;
      const c=clips[i], s=sources[c.source-1], video=document.createElement("video");
      monitor.querySelector("video")?.pause();
      const label=document.createElement("p");
      label.textContent=`${i+1} · ${s.title}${c.caption?"　"+c.caption:""}`;
      video.controls=true;video.playsInline=true;monitor.replaceChildren(video,label);monitor.hidden=false;
      let ended=false,armed=false;
      const current=()=>!ended&&token===generation&&monitor.contains(video)&&!!form.closest("dialog[open]");
      const advance=()=>{
        if(!current())return;
        ended=true;video.pause();
        if(sequence&&i+1<clips.length)segment(i+1);
        else video.onplay=()=>{if(token===generation&&monitor.contains(video))play(sequence?0:i,sequence)};
      };
      function boundary(t){
        if(current()&&armed&&!video.seeking&&t>=c.to/fps-.005)advance();
      }
      function frame(_now,info){
        if(!current())return;
        boundary(info.mediaTime);
        if(current())video.requestVideoFrameCallback(frame);
      }
      video.onloadedmetadata=()=>{
        if(!current())return;
        video.currentTime=c.from/fps;armed=true;
        video.play().catch(()=>{});
        if(video.requestVideoFrameCallback)video.requestVideoFrameCallback(frame);
      };
      video.ontimeupdate=()=>boundary(video.currentTime);
      video.onseeking=()=>{if(current()&&armed&&video.currentTime<c.from/fps-.01)video.currentTime=c.from/fps};
      video.onended=advance;
      video.onerror=()=>{if(current())fail(Error("这段视频无法播放，请检查该版本的本地文件。"))};
      video.src=url(s.file);
    }
    segment(index);
    monitor.scrollIntoView({block:"nearest"});
  }
  form.oninput=e=>{
    const row=e.target.closest("[data-index]");if(!row)return;
    const c=clips[Number(row.dataset.index)];
    if(e.target.dataset.bound)c[e.target.dataset.bound]=asFrame(e.target);
    else if(e.target.hasAttribute("data-caption"))c.caption=e.target.value;
    invalidate();status();
  };
  form.onclick=e=>{
    if(working)return;
    if(e.target.closest("[data-cut-refresh]"))return refresh();
    const copy=e.target.closest("[data-cut-copy]");
    if(copy){
      if(canReplace()){clips=copyClips(plan[copy.dataset.cutCopy]);rows();}
      return;
    }
    if(e.target.closest("[data-cut-play]"))return play(0,true);
    if(e.target.closest("[data-cut-add]")){
      const source=Number(form.querySelector("[data-cut-source]").value),s=sources[source-1];
      const existing=clips.filter(c=>c.source===source).sort((a,b)=>a.from-b.from);
      let from=0,to=s.frames;
      for(const c of existing){if(c.from>from){to=c.from;break}from=Math.max(from,c.to);}
      if(from>=to){fail(Error("这段素材已全部使用。可以先缩短已有片段，再添加其他部分。"));return}
      clips.push({source,from,to,caption:s.line,reason:""});rows();list.lastElementChild?.scrollIntoView({block:"nearest"});return;
    }
    const op=e.target.closest("[data-op]");if(!op)return;
    const i=Number(op.closest("li").dataset.index);
    if(op.dataset.op==="play")return play(i,false);
    if(op.dataset.op==="remove")clips.splice(i,1);
    else {const j=i+(op.dataset.op==="up"?-1:1);[clips[i],clips[j]]=[clips[j],clips[i]];}
    rows();
  };
  async function refresh(){
    working=true;form.inert=true;status();
    let message="";
    try{
      const record=await reload();
      if(!form.closest("dialog[open]"))return;
      if(record.plan.version===plan.version)message="已核对最新方案";
      else if(canReplace()){
        plan=record.plan;clips=openingClips(plan);rows();message="已载入最新方案";
      }else return;
      notice=record.notice;
      dialog.querySelector(".modal-error").textContent="";
    }catch(err){if(form.closest("dialog[open]"))fail(err)}
    finally{working=false;form.inert=false;if(form.closest("dialog[open]"))status(message);}
  }
  async function commit(exporting){
    if(working||error())return;
    working=true;form.inert=true;status();invalidate();
    let message="";
    try{
      const record=await save(plan.version,clips);
      if(!form.closest("dialog[open]"))return;
      plan=record.plan;notice=record.notice;clips=copyClips(plan.clips);rows();
      dialog.querySelector(".modal-error").textContent="";
      if(exporting)await submit(plan.version,form);
      else message="剪辑方案已保存";
    }catch(err){if(form.closest("dialog[open]"))fail(err)}
    finally{
      working=false;form.inert=false;
      if(form.closest("dialog[open]"))status(message);
    }
  }
  saveButton.onclick=()=>commit(false);exportButton.onclick=()=>commit(true);
  rows();
}
