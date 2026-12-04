const categories = {character:"人物", scene:"场景"};
const sizes = {"1024*1536":"竖幅 · 1024 × 1536", "1536*1024":"横幅 · 1536 × 1024", "1024*1024":"方形 · 1024 × 1024"};
const $ = selector => document.querySelector(selector);

export function createLibrary({api, esc, url, button, field, modal, close, toast, fail, project, shot, updateProject, generate}) {
  let images = [], category = "", picker = null;
  let requestNumber = 0;
  const byId = id => images.find(a => a.id === id);
  const label = a => categories[a.category];
  const imageTag = (a, lazy=false) => `<img src="${url(a.file)}" alt="${esc(a.name)}"${lazy?' loading="lazy"':""}>`;

  async function refresh() {
    const number = ++requestNumber;
    const next = await api("/api/assets");
    if (number !== requestNumber) return;
    const changed = JSON.stringify(next) !== JSON.stringify(images);
    images = next;
    if (changed && !$("#assets-view").hidden) render();
  }

  function render() {
    const query = $("#library-search").value.trim().toLowerCase();
    const archived = $("#library-scope").value === "archived";
    document.querySelectorAll(".library-types button").forEach(b => b.classList.toggle("active", b.dataset.category === category));
    const visible = images.filter(a => !!a.archived === archived && (!category || category === a.category) &&
      (a.name + " " + a.prompt).toLowerCase().includes(query));
    $("#asset-grid").innerHTML = visible.map((a,i) => `<button class="asset-card" data-do="asset-detail" data-id="${a.id}">
      ${imageTag(a,i>=12)}<span class="asset-caption"><small>${label(a)}</small><strong>${esc(a.name)}</strong></span></button>`).join("") ||
      `<p class="empty">${query ? "未找到匹配的资产图。" : archived ? "这里还没有已归档的资产图。" : "还没有这类资产图，可以生成或导入一张。"}</p>`;
  }

  function fields(mode, a = {}) {
    const type = a.category || category || "character";
    const form = `<form id="asset-form" class="asset-form">
      ${field("类别",`<select name="category">${Object.entries(categories).map(([k,v])=>`<option value="${k}" ${k===type?"selected":""}>${v}</option>`).join("")}</select>`)}
      ${field("资产名称",`<input name="name" required maxlength="120" value="${esc(a.name||"")}" placeholder="如：女主阿晴、雨后街角">`)}
      ${mode==="upload"?field("图片文件",'<input name="file" required type="file" accept="image/jpeg,image/png,image/webp">'):""}
      ${field(mode==="generate"?"画面描述":"资产描述",`<textarea name="prompt" rows="4" maxlength="8000" ${mode==="generate"?"required":""} placeholder="描述人物外貌、服装，或场景布局、光线和风格">${esc(a.prompt||"")}</textarea>`)}
      ${mode==="generate"?field("图片尺寸",`<select name="size">${Object.entries(sizes).map(([k,v])=>`<option value="${k}" ${k===(type==="scene"?"1536*1024":"1024*1536")?"selected":""}>${v}</option>`).join("")}</select>`):""}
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
    modal(a.name,`<div class="asset-preview">${imageTag(a)}</div><p class="hint">${label(a)} · ${esc(a.source)}${a.archived?" · 已归档":""}</p>${a.prompt?`<p class="asset-description">${esc(a.prompt)}</p>`:""}`,
      download + button("asset-edit","编辑","light","pencil",key) +
      button("asset-archive",a.archived?"恢复到资产库":"归档","light","",key) + button("asset-ask-delete","删除","light danger","",key));
  }

  function linked(s) {
    return (s.assetIds || []).map(id=>project().shotAssets?.[id]).filter(Boolean);
  }

  function shotPanel(s) {
    const attached = linked(s);
    const rows = attached.map((a,i)=>`<div class="linked-asset">${imageTag(a)}<span><small>图${i+1+(s.reference?1:0)} · ${label(a)}</small>${esc(a.name)}</span>
      <button class="text-btn" data-do="asset-unlink" data-id="${a.id}" aria-label="移除${esc(a.name)}">移除</button></div>`).join("");
    return `<div class="field-title"><span>分镜资产图</span><button class="text-btn" data-do="asset-pick">选择资产图</button></div>${rows||'<div class="secondary">可同时引用人物和场景。</div>'}`;
  }

  function pickerGrid() {
    const query = $("#picker-search").value.trim().toLowerCase();
    const visible = images.filter(a=>(!a.archived || picker.original.includes(a.id)) &&
      (a.name+" "+label(a)).toLowerCase().includes(query));
    $("#picker-grid").innerHTML = visible.map((a,i)=>`<label class="picker-card">
      <input type="checkbox" value="${a.id}" ${picker.ids.includes(a.id)?"checked":""}>${imageTag(a,i>=12)}
      <span><small>${label(a)}</small> ${esc(a.name)}</span></label>`).join("")||'<p class="empty">没有可选图片，可在资产库生成或导入。</p>';
    $("#picker-count").textContent = `已选 ${picker.ids.length} 张`;
  }

  async function pick() {
    const p=project(), s=shot();
    await refresh();
    if(project()?.id!==p.id||shot()?.id!==s.id)return;
    picker = {pid:p.id, sid:s.id, revision:p.revision, ids:[...s.assetIds], original:[...s.assetIds], max:s.reference?9:10};
    modal("选择分镜资产图",'<div class="library-search"><input id="picker-search" type="search" aria-label="查找资产" placeholder="搜索人物或场景"><span class="hint" id="picker-count"></span></div><div id="picker-grid" class="picker-grid"></div>',
      button("close","取消","light")+button("asset-apply","应用到镜头","accent","check"));
    pickerGrid();
  }

  async function assign(pid,sid,revision,ids) {
    const updated=await api(`/api/projects/${pid}/shots/${sid}`,"PATCH",{revision,assetIds:ids});
    if(project()?.id===pid)updateProject(updated);
  }

  async function handle(action, el) {
    const id=el.dataset.id;
    switch(action) {
      case "asset-filter": category=el.dataset.category;render();break;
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
          await generate(values);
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
      case "asset-pick": await pick();break;
      case "asset-apply": await assign(picker.pid,picker.sid,picker.revision,picker.ids);close();toast("分镜资产图已保存");break;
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
    if(el.matches("#picker-grid input")){
      if(el.checked && picker.ids.length>=picker.max){el.checked=false;fail(Error("加上镜头参考图，每镜最多可选 10 张。"));return}
      picker.ids=picker.ids.filter(id=>id!==el.value);
      if(el.checked)picker.ids.push(el.value);
      $("#picker-count").textContent=`已选 ${picker.ids.length} 张`;
    }
    if(el.matches("#asset-form [name=category]") && $("#asset-form [name=size]"))
      $("#asset-form [name=size]").value=el.value==="scene"?"1536*1024":"1024*1536";
    if(el.matches("#asset-form [type=file]") && el.files[0] && !$("#asset-form [name=name]").value.trim())
      $("#asset-form [name=name]").value=el.files[0].name.replace(/\.[^.]+$/,"").slice(0,120);
  });
  return {byId,refresh,render,shotPanel,handle};
}
