// The same voice keys are used for character defaults and per-generation overrides.
export function voiceOptions(profiles, system, esc, selected="", automatic="万相自动") {
  const option=(key,name)=>`<option value="${esc(key)}"${key===selected?" selected":""}>${esc(name)}</option>`;
  const own=profiles.filter(p=>p.status==="ready").map(p=>option("profile:"+p.id,p.name)).join("");
  const built=Object.entries(system||{}).map(([key,name])=>option(key,name)).join("");
  return option("",automatic)+(own?`<optgroup label="音色资产">${own}</optgroup>`:"")+
    (built?`<optgroup label="系统音色">${built}</optgroup>`:"");
}

export function mountCasting(container,{characters,profiles,system,saved=[],esc,onChange=()=>{},hasUploadKey}) {
  const rows=characters.map(a=>({assetId:a.id,speaker:a.name,voice:saved.find(r=>r.assetId===a.id)?.voice??a.voice??""}));
  rows.push(...saved.filter(r=>!r.assetId).map(r=>({...r})));
  if(!rows.length)rows.push({assetId:"",speaker:"画面主角",voice:""});
  const ready=new Map(profiles.filter(p=>p.status==="ready").map(p=>["profile:"+p.id,p]));
  for(const row of rows)if(!ready.has(row.voice)&&!Object.hasOwn(system||{},row.voice))row.voice="";
  const selection=()=>rows.filter(r=>r.voice).map(r=>({...r,speaker:r.speaker.trim()}));
  function audition(key){
    const p=ready.get(key);
    return p?.hasSample?`<details><summary>试听样音</summary><audio controls preload="none" aria-label="试听${esc(p.name)}" src="/api/voice-profiles/${esc(p.id)}/sample"></audio></details>`:"";
  }
  function notify(){
    const overrides=rows.filter(r=>!r.assetId||r.voice!==(characters.find(a=>a.id===r.assetId)?.voice||""));
    onChange(selection(),overrides.map(r=>({...r})));
  }
  function render(){
    container.innerHTML=`<div class="title-row"><strong>角色音色</strong><button type="button" class="text-btn" data-add-speaker>＋ 添加说话人</button></div>
      <div class="cast-rows">${rows.map((r,i)=>`<div class="cast-row" data-row="${i}">
        ${r.assetId?`<span>${esc(r.speaker)}</span>`:`<input data-speaker aria-label="说话角色" maxlength="120" placeholder="角色名或旁白" value="${esc(r.speaker)}">`}
        <select data-voice aria-label="${esc(r.speaker||"角色")}的音色">${voiceOptions(profiles,system,esc,r.voice)}</select>
        ${r.assetId?"":'<button type="button" class="text-btn" data-remove-speaker aria-label="移除说话人">×</button>'}
        <div class="cast-audition">${audition(r.voice)}</div></div>`).join("")}</div>
      <p class="hint" data-cast-help>${hasUploadKey?"选择音色后，工作台会将样音交给万相。系统音色或缺少样音的旧音色首次使用时会消耗少量语音合成套餐额度。":"选择音色后会使用套餐合成短样音交给万相。配置北京常规百炼 Key 可直接使用本机保存的样音。"} 同一段视频最多 5 种参考音色。</p>`;
    container.querySelector("[data-cast-help]").hidden=!selection().length;
  }
  container.oninput=e=>{
    if(!e.target.matches("[data-speaker]"))return;
    rows[Number(e.target.closest("[data-row]").dataset.row)].speaker=e.target.value;notify();
  };
  container.onchange=e=>{
    if(!e.target.matches("[data-voice]"))return;
    const row=e.target.closest("[data-row]"),sample=row.querySelector(".cast-audition");
    rows[Number(row.dataset.row)].voice=e.target.value;
    sample.querySelector("audio")?.pause();
    sample.innerHTML=audition(e.target.value);
    container.querySelector("[data-cast-help]").hidden=!selection().length;notify();
  };
  container.onclick=e=>{
    if(e.target.closest("[data-add-speaker]")){
      rows.push({assetId:"",speaker:"",voice:""});render();container.querySelector(".cast-row:last-child input").focus();notify();
    }else if(e.target.closest("[data-remove-speaker]")){
      rows.splice(Number(e.target.closest("[data-row]").dataset.row),1);render();notify();
    }
  };
  render();
  return selection;
}
