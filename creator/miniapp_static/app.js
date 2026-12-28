"use strict";
(() => {
  const tg = window.Telegram?.WebApp;
  const root = document.documentElement;
  const $ = id => document.getElementById(id);
  const view = $("view"), notice = $("notice"), nav = $("navigation");
  const splash = $("splash");
  let booting = true;
  function dismissSplash() {
    if (!booting) return;
    booting = false;
    splash.classList.add("finished");
    clearTimeout(splashDeadline);
  }
  // No artificial waiting: reveal on real data/error, with a fallback for slow connections.
  const splashDeadline = setTimeout(dismissSplash, 6500);
  const menu = {
    home: "Обзор", bots: "Мои боты", catalog: "Шаблоны", earnings: "Монетизация",
    admin_sections: "Все разделы", admin_home: "Центр управления", admin_bots: "Боты", admin_clients: "Клиенты",
    admin_finance: "Финансы", admin_networks: "Монетизация", admin_settings: "Настройки", admin_security: "Безопасность"
  };
  const owners = ["home", "bots", "catalog", "earnings"];
  const admins = ["admin_home", "admin_bots", "admin_clients", "admin_sections"];
  const adminDirectory = [
    ["admin_finance","Платежи, выводы и сверка","баланс деньги выплаты заявки долг резерв"],
    ["admin_networks","Рекламные сети","реклама доход заработок boostly mgram"],
    ["admin_settings","Тарифы и допуск заявок","цены стоимость хостинг"],
    ["admin_security","Команда, журнал и диагностика","права доступ администраторы мониторинг ошибки"],
    ["admin_bots","Каталог и состояние ботов","боты запущены остановлены ошибки"],
    ["admin_clients","CRM и ограничения","клиенты блокировка пользователи люди"],
  ];
  let directoryTarget = "", directoryQuery = "";
  const periods = [["7", "7 дней"], ["30", "30 дней"], ["all", "Всё время"]];
  const templates = [["all", "Все"], ["clicker", "Кликер"], ["refbot", "Реф. бот"], ["starbot", "RefStars"],
    ["microtasks", "Задания"], ["digishop", "Цифровой магазин"], ["gram","GRAM Арена"]];
  const statuses = [["all", "Все"], ["running", "Запущены"], ["stopped", "Остановлены"],
    ["error", "Ошибки"], ["restarting", "Перезапуск"]];
  let admin = false, active = "home", params = {}, serial = 0, pending = null, themeOverride = false;
  let botListParams = {}, adminBotListParams = {}, adminClientListParams = {};
  let settingsTab = "tariffs";
  let backAction = null, nativeBack = false, draftDirty = false, lastBalance = null;
  const safe = fn => { try { return fn(); } catch (_) { return undefined; } };
  const supported = version => safe(() => tg?.isVersionAtLeast?.(version)) === true;
  function setDirty(value) {
    if (draftDirty === value) return;
    draftDirty = value;
    if (supported("6.2")) safe(() => value ? tg.enableClosingConfirmation?.() : tg.disableClosingConfirmation?.());
  }
  function guardNavigation(action) {
    if (!draftDirty) { action(); return; }
    const seq = serial;
    const accept = ok => { if (ok && seq === serial) { setDirty(false); action(); } };
    if (supported("6.2") && typeof tg?.showConfirm === "function") {
      try { tg.showConfirm("Отбросить неопубликованные изменения?", accept); return; } catch (_) { /* browser fallback */ }
    }
    accept(window.confirm("Отбросить неопубликованные изменения?"));
  }
  function setBack(action) {
    backAction = action;
    $("back").hidden = !action || nativeBack;
    if (nativeBack) safe(() => action ? tg.BackButton.show() : tg.BackButton.hide());
  }
  function goBack() {
    if (view.getAttribute("aria-busy") !== "true") backAction?.();
  }
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented || !backAction ||
        event.target?.matches?.("input,textarea,select,[contenteditable=true]")) return;
    event.preventDefault();
    goBack();
  });
  if (supported("6.1") && typeof tg?.BackButton?.onClick === "function") {
    safe(() => { tg.BackButton.onClick(goBack); nativeBack = true; });
  }
  $("back").addEventListener("click", goBack);
  function haptic(kind) { if (supported("6.1")) safe(() => tg.HapticFeedback?.[kind === "light" ? "impactOccurred" : "notificationOccurred"]?.(kind)); }
  function updateOffline() { $("offline").hidden = navigator.onLine !== false; }
  window.addEventListener("online", updateOffline); window.addEventListener("offline", updateOffline); updateOffline();
  function editing() {
    root.classList.toggle("editing", Boolean(document.activeElement?.matches("input:not([type=range]), textarea, select")));
  }
  if (typeof ResizeObserver === "function") {
    const observer=new ResizeObserver(()=>root.style.setProperty("--nav-block-size",`${Math.ceil(nav.getBoundingClientRect().height)+24}px`));
    observer.observe(nav);
  }
  document.addEventListener("focusin", editing); document.addEventListener("focusout", () => setTimeout(editing, 0));
  function topOfPage() { window.scrollTo(0,0); $("title").focus({preventScroll:true}); }

  const paths = {
    arrow:"M5 12h14 M13 6l6 6-6 6", spark:"M12 2l2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z",
    clicker:"M10 3L4 13h7l-1 8 10-12h-8l2-6z", refbot:"M8 3a3 3 0 1 0 0 6 3 3 0 0 0 0-6 M16 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6 M4 21v-4a4 4 0 0 1 4-4 M12 21v-2a4 4 0 0 1 4-4 M20 21v-2 M8 10l5 3",
    starbot:"M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z", microtasks:"M5 4h14v16H5z M8 9l2 2 4-4 M8 16h8", gram:"M3 4h18v16H3z M7 12h4 M9 10v4 M15 10h1 M17 14h1", digishop:"M4 8h16l-1 13H5z M8 8V6a4 4 0 0 1 8 0v2",
    home:"M3 10 12 3l9 7v11h-6v-7H9v7H3z", bots:"M5 8h14v12H5z M12 4v4 M9 13h.1 M15 13h.1 M9 17h6 M2 12v4 M22 12v4",
    catalog:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    earnings:"M3 20h18 M5 15l6-6 4 4 6-8 M15 5h6v6", clients:"M16 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2 M9.5 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M17 4a4 4 0 0 1 0 7 M21 21v-2a4 4 0 0 0-4-4",
    finance:"M4 6h16v14H4z M4 10h16 M15 15h5 M4 6l12-3v3", settings:"M4 6h16 M4 12h16 M4 18h16 M8 3v6 M16 9v6 M10 15v6"
  };
  const navIcons = {home:"home",bots:"bots",catalog:"catalog",earnings:"earnings",admin_home:"home",admin_bots:"bots",
    admin_clients:"clients",admin_finance:"finance",admin_networks:"earnings",admin_settings:"settings",admin_security:"shield"};
  Object.assign(paths,{admin_sections:"M4 5h16M4 12h16M4 19h16",shield:"M12 3 21 7v5c0 5-4 8-9 10-5-2-9-5-9-10V7z M8 12l3 3 5-5",back:"M15 5l-7 7 7 7",sun:"M12 3v2 M12 19v2 M3 12h2 M19 12h2 M5.6 5.6l1.5 1.5 M16.9 16.9l1.5 1.5 M5.6 18.4l1.5-1.5 M16.9 7.1l1.5-1.5 M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8",moon:"M20.5 15A9 9 0 0 1 9 3.5 9 9 0 1 0 20.5 15z",refresh:"M20 11a8 8 0 1 0-2 6 M20 4v7h-7",close:"M10 4H4v16h6 M9 12h12 M17 8l4 4-4 4",fullscreen:"M9 3H3v6 M15 3h6v6 M3 15v6h6 M21 15v6h-6"});
  function navMark(key) {
    const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg"), path=document.createElementNS(ns,"path");
    svg.setAttribute("viewBox","0 0 24 24"); svg.setAttribute("aria-hidden","true"); svg.classList.add("nav-icon");
    path.setAttribute("d",paths[navIcons[key] || key]); svg.append(path); return svg;
  }

  function el(tag, text = null, cls = "") {
    const node = document.createElement(tag);
    if (text !== null && text !== undefined) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }
  function button(text, fn, cls = "") {
    const b = el("button", text, cls); b.type = "button"; b.addEventListener("click", fn); return b;
  }
  function setNotice(text, error = false) {
    const busy = !error && /^(Загрузка|Подготавливаем|Выполняем|Сохраняем|Проверяем)/.test(text);
    notice.textContent = text; notice.hidden = !text;
    notice.classList.toggle("error", error);
    notice.classList.toggle("busy", busy);
    notice.classList.toggle("success", !busy && !error && Boolean(text));
    view.setAttribute("aria-busy", String(busy));
    view.classList.toggle("view-ready", !busy);
    view.querySelector(".skeleton")?.remove();
    if (busy && !view.childElementCount) {
      const sk = el("div", null, "skeleton"); sk.setAttribute("aria-hidden", "true");
      const tiles = el("div", null, "skeleton-grid");
      for (let i=0;i<4;i++) tiles.append(el("div", null, "skeleton-tile"));
      sk.append(tiles, el("div", null, "skeleton-panel")); view.append(sk);
    }
    if (!busy) dismissSplash();
  }
  function theme() {
    if (!themeOverride) {
      const color = tg?.themeParams?.bg_color;
      const rgb = typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color) ? color.slice(1).match(/../g).map(x=>parseInt(x,16)) : null;
      const dark = tg?.colorScheme === "dark" || (tg?.colorScheme !== "light" && (rgb ? (rgb[0]*299+rgb[1]*587+rgb[2]*114)/1000 < 128 : matchMedia("(prefers-color-scheme: dark)").matches));
      root.dataset.theme = dark ? "dark" : "light";
    }
    const dark = root.dataset.theme === "dark", bg = dark ? "#08080c" : "#f4f1f8";
    $("theme").title = dark ? "Obsidian Neon · переключить на Pearl Violet" : "Pearl Violet · переключить на Obsidian Neon";
    $("theme").replaceChildren(navMark(dark ? "sun" : "moon"));
    if (supported("6.9")) { safe(() => tg.setHeaderColor?.(bg)); safe(() => tg.setBackgroundColor?.(bg)); }
    if (supported("7.10")) safe(() => tg.setBottomBarColor?.(bg));
  }
  theme();
  safe(() => tg?.onEvent?.("themeChanged", theme));
  $("refresh").replaceChildren(navMark("refresh")); $("refresh").setAttribute("aria-label","Обновить");
  $("close").replaceChildren(navMark("close")); $("close").setAttribute("aria-label","В чат");
  $("back").append(navMark("back")); $("fullscreen").append(navMark("fullscreen"));
  if (supported("8.0") && typeof tg?.requestFullscreen === "function") {
    $("fullscreen").hidden=false;
    const syncFullscreen=()=>$("fullscreen").setAttribute("aria-pressed",String(Boolean(tg.isFullscreen)));
    syncFullscreen();safe(()=>tg.onEvent?.("fullscreenChanged",syncFullscreen));
    $("fullscreen").addEventListener("click",()=>safe(()=>tg.isFullscreen ? tg.exitFullscreen?.() : tg.requestFullscreen()));
  }
  $("theme").addEventListener("click", () => {
    themeOverride = true;
    const dark = root.dataset.theme === "dark" || (!root.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "light" : "dark"; theme(); haptic("light");
  });
  function navigation() {
    setDirty(false);
    const isAdminView = active.startsWith("admin_");
    $("scope").textContent = isAdminView ? "ПАНЕЛЬ АДМИНИСТРАТОРА" : "ЛИЧНОЕ ПРОСТРАНСТВО";
    root.dataset.adminView = String(isAdminView);view.dataset.screen=active;
    $("title").textContent = active === "bot_analytics" ? "Аналитика" : active === "bot_design" ? "Студия оформления" : ["bot_card","admin_bot_card"].includes(active) ? "Карточка бота" : active === "admin_client_card" ? "Карточка клиента" : menu[active] || "Веб-кабинет";
    setBack(active === directoryTarget && isAdminView ? ()=>load("admin_sections") : active === "admin_client_card" ? ()=>load("admin_clients",adminClientListParams) : active === "admin_bot_card" ? ()=>load("admin_bots",adminBotListParams) : active === "bot_card" ? ()=>load("bots",botListParams) : ["bot_design","bot_analytics"].includes(active) || (active === "earnings" && params.bot_id) ? ()=>openBot(params.bot_id) : active !== "home" && active !== "admin_home" ? ()=>load(isAdminView?"admin_home":"home") : null);
    const selected = ["bot_card","bot_design","bot_analytics"].includes(active) ? "bots" : active === "admin_bot_card" ? "admin_bots" : active === "admin_client_card" ? "admin_clients" : isAdminView && !admins.includes(active) ? "admin_sections" : active;
    nav.dataset.ownerNav=String(!isAdminView);
    if(!isAdminView) nav.style.setProperty("--nav-pos",`${(Math.max(0,owners.indexOf(selected))+.5)*25}%`);
    nav.replaceChildren();
    for (const key of (isAdminView ? admins : owners)) {
      const b = button("", () => { if(key!==selected || active!==key)guardNavigation(()=>{haptic("light");directoryTarget="";directoryQuery="";load(key);}); }, key === selected ? "active" : "");
      const mark=navMark(key), icon=el("span",null,"nav-icon-wrap");
      icon.append(mark); b.append(icon,el("span",key==="admin_home"?"Обзор":key==="admin_sections"?"Ещё":menu[key],"nav-label"));
      if (key === selected) b.setAttribute("aria-current", "page");
      nav.append(b);
    }
    const mode = $("mode"); mode.replaceChildren(); mode.hidden = !admin;
    if (admin) {
      const personal=button("Мой кабинет", () => guardNavigation(()=>{haptic("light");load("home");}), isAdminView ? "" : "active");
      const administration=button("Админка", () => guardNavigation(()=>{haptic("light");load("admin_home");}), isAdminView ? "active" : "");
      personal.setAttribute("aria-pressed",String(!isAdminView));administration.setAttribute("aria-pressed",String(isAdminView));
      mode.append(personal,administration);
    }
  }
  function metric(label, value, cls) {
    const m = el("div", null, "metric"); m.append(el("div", label, "label"), el("span", value ?? "Нет данных", `value ${cls || ""}`)); return m;
  }
  function metrics(...entries) { const g = el("section", null, "metrics"); for (const e of entries) g.append(metric(...e)); view.append(g); }
  function panel(title, text) { const p = el("section", null, "panel"); p.append(el("h2", title)); if (text) p.append(el("p", text, "muted")); view.append(p); return p; }
  function kv(parent, label, value, cls = "") { const r = el("div", null, "kv"); r.append(el("span", label), el("b", value ?? "Нет данных", cls)); parent.append(r); }
  function table(parent, headers, rows) {
    const wrap = el("div", null, "table-wrap"), t = el("table"), head = el("thead"), hr = el("tr"), body = el("tbody");
    for (const h of headers) { const th = el("th", h); th.scope = "col"; th.setAttribute("role","columnheader"); hr.append(th); }
    t.setAttribute("role","table");head.setAttribute("role","rowgroup");body.setAttribute("role","rowgroup");hr.setAttribute("role","row");head.append(hr); t.append(head, body);
    for (const row of rows) { const tr = el("tr");tr.setAttribute("role","row"); for (const val of row) { const td = el("td");td.setAttribute("role","cell"); if (val instanceof Node) td.append(val); else td.textContent = val ?? "Нет данных"; td.dataset.label=headers[tr.childElementCount]; tr.append(td); } body.append(tr); }
    if (!rows.length) { const tr = el("tr"), td = el("td", "Нет записей по выбранным условиям."); td.colSpan = headers.length; tr.append(td); body.append(tr); }
    wrap.tabIndex=0;wrap.setAttribute("role","region");wrap.setAttribute("aria-label",headers.join(", "));wrap.append(t); parent.append(wrap);
  }
  function pager(parent, d) {
    const p = el("div", null, "pager");
    const prev = button("← Назад", () => load(active, {...params, page:d.page-1})); prev.disabled = d.page === 0;
    const next = button("Далее →", () => load(active, {...params, page:d.page+1})); next.disabled = d.page+1 >= d.pages;
    p.append(prev, el("span", `${d.page+1} / ${d.pages} · ${d.total} записей`, "muted"), next); parent.append(p);
  }
  function selectField(parent, label, values, key) {
    const l = el("label", label, "field"), s = el("select"); s.setAttribute("aria-label",label);
    for (const [v, title] of values) { const option = el("option", title); option.value = v; s.append(option); }
    s.value = params[key] || "all"; l.append(s); parent.append(l); return s;
  }
  function filters(parent, clients = false) {
    const f = el("div", null, "filters"), l = el("label", clients ? "Поиск · ID, username или имя" : "Поиск · ID или username", "field"), q = el("input");
    q.maxLength = 65; q.type = "search"; q.placeholder = "Введите запрос"; q.value = params.q || ""; l.append(q); f.append(l);
    const a = clients ? selectField(f, "CRM-статус", [["all","Все"],["normal","Без отметки"],["followup","Нужна связь"],["priority","Приоритет"],["resolved","Решено"]], "stage") : selectField(f, "Состояние", statuses, "status");
    const b = clients ? null : selectField(f, "Шаблон", templates, "template");
    const c = selectField(f, "Условие", clients ? [["all","Все"],["paused","Заказы на паузе"],["banned","Заблокированы"],["withbots","Есть боты"],["withoutbots","Нет ботов"],["errors","Есть ошибки"],["vip","Есть VIP"]] : [["all","Все"],["vip","VIP"],["sale","На продаже"],["empty","Нет остатка"]], "flag");
    let owner = null;
    if(active === "admin_bots"){
      const label=el("label","ID владельца","field");owner=el("input");owner.inputMode="numeric";owner.maxLength=19;
      owner.placeholder="Все владельцы";owner.value=params.owner_id||"";label.append(owner);f.append(label);
    }
    function apply() { const n = {q:q.value.trim(),flag:c.value}; n[clients ? "stage" : "status"] = a.value; if (b) n.template = b.value; if(owner?.value.trim())n.owner_id=owner.value.trim();load(active, n); }
    q.addEventListener("keydown", e => { if (e.key === "Enter") apply(); });
    f.append(button("Применить", apply, "primary"), button("Сбросить", () => load(active))); parent.append(f);
  }
  // Static vector geometry: no canvas animation, inline styles or external graphics.
  function obsidianArtwork() {
    const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 360 180");svg.setAttribute("preserveAspectRatio","xMidYMid slice");
    svg.setAttribute("aria-hidden","true");svg.classList.add("wallet-orbit");
    for(let i=0;i<16;i++){
      const path=document.createElementNS(ns,"path");
      path.setAttribute("d",`M ${195+i*5} -18 C ${180+i*5} 24 ${139+i*8} 66 ${218+i*5} 91 S ${375+i*3} ${119+i*2} ${414+i*2} ${169+i*4}`);
      path.setAttribute("class",i%5===0?"orbit-line orbit-major":"orbit-line");svg.append(path);
    }
    return svg;
  }
  function distribution(d) {
    const p=panel("Состояние ботов");p.classList.add("status-panel");
    const items=[["Запущены",d.running,"running"],["Остановлены",d.stopped,"stopped"],["Перезапуск",d.restarting,"restarting"],["Ошибки",d.errors,"error"]];
    const other=d.total-items.reduce((sum,item)=>sum+item[1],0);if(other>0)items.push(["Другой статус",other,"other"]);
    const body=el("div",null,"status-body"), ring=el("div",null,"status-ring"), ns="http://www.w3.org/2000/svg";
    const svg=document.createElementNS(ns,"svg");svg.setAttribute("viewBox","0 0 120 120");svg.setAttribute("aria-hidden","true");
    const defs=document.createElementNS(ns,"defs");
    for(const key of ["running","stopped","restarting","error"]){
      const gradient=document.createElementNS(ns,"linearGradient");gradient.id=`status-${key}-fill`;
      gradient.setAttribute("x1","0");gradient.setAttribute("y1","0");gradient.setAttribute("x2","1");gradient.setAttribute("y2","1");
      gradient.setAttribute("class",`ring-${key}`);
      for(const [offset,cls] of [["0%","ring-highlight"],["100%","ring-base"]]){
        const stop=document.createElementNS(ns,"stop");stop.setAttribute("offset",offset);stop.setAttribute("class",cls);gradient.append(stop);
      }
      defs.append(gradient);
    }
    svg.append(defs);
    const circumference=2*Math.PI*46;
    function circle(cls){const c=document.createElementNS(ns,"circle");c.setAttribute("cx","60");c.setAttribute("cy","60");c.setAttribute("r","46");c.setAttribute("class",cls);svg.append(c);return c;}
    circle("ring-track");let offset=0;
    for(const [,value,key] of items){
      if(!Number.isFinite(value)||value<=0||d.total<=0)continue;
      const length=circumference*value/d.total, gap=items.filter(item=>item[1]>0).length>1?Math.min(3,length*.24):0;
      const c=circle(`ring-segment ring-${key}`);c.setAttribute("stroke-dasharray",`${Math.max(0,length-gap)} ${circumference}`);
      c.setAttribute("stroke-dashoffset",String(-offset-gap/2));offset+=length;
    }
    const center=el("div",null,"ring-center");center.append(el("strong",d.running),el("small",`из ${d.total}`));ring.append(svg,center);
    ring.setAttribute("role","img");ring.setAttribute("aria-label",`Запущено ${d.running} из ${d.total} ботов`);
    const legend=el("div",null,"status-legend");
    for(const [label,value,key] of items){const row=el("div",null,"legend-row"), dot=el("i",null,`legend-dot ring-${key}`);dot.setAttribute("aria-hidden","true");row.append(dot,el("span",label),el("b",value));legend.append(row);}
    body.append(ring,legend);p.append(body,el("p","По записям базы креатора, не проверка доступности в Telegram.","status-note muted"));
  }
  function projectAction(label,detail,icon,action,cls=""){
    const b=button("",action,`project-action ${cls}`), mark=el("span",null,"project-mark"), copy=el("span",null,"project-copy");
    mark.append(navMark(icon));copy.append(el("b",label),el("small",detail));b.append(mark,copy,navMark("arrow"));return b;
  }
  function periodControls(parent, period) { const p = el("div", null, "pills"); for (const [k,v] of periods) p.append(button(v, () => load(active,{...params,period:k}), k === period ? "active" : "")); parent.append(p); }
  function controlRow(parent, label, value, detail, action, urgent = false) {
    const r=el("div",null,"control-row"), copy=el("div",null,"control-copy");
    copy.append(el("strong",label),el("small",detail));
    const count=el("b",String(value),urgent && value>0?"bad":"");
    if(action){
      const target=button("",action,"control-link");
      target.append(copy,count,el("span","›","control-arrow"));r.append(target);
    }else{r.append(copy,count);}
    parent.append(r);
  }
  function adminControl(d) {
    const f=d.finance, c=d.crm;
    const summary=el("section",null,"admin-summary");summary.setAttribute("aria-label","Сводка платформы");
    const lead=button("",()=>load("admin_bots"),"admin-summary-lead"), leadCopy=el("span",null,"admin-summary-copy");
    leadCopy.append(el("small","БОТЫ ПЛАТФОРМЫ"),el("strong",d.total),el("span","Открыть каталог"));lead.append(leadCopy,navMark("arrow"));
    const counts=el("div",null,"admin-summary-counts");
    for(const [label,value,icon,route,options,cls] of [["Клиенты",d.clients,"clients","admin_clients",{},""],
      ["Запущены",d.running,"bots","admin_bots",{status:"running"},"good"],["Ошибки",d.errors,"settings","admin_bots",{status:"error"},d.errors?"bad":""]]){
      const b=button("",()=>load(route,options),"admin-kpi"), copy=el("span",null,"admin-kpi-copy");copy.append(el("small",label),el("strong",value,cls));b.append(navMark(icon),copy);counts.append(b);
    }
    summary.append(lead,counts);view.append(summary);
    const attention=panel("Требуют внимания","Сигналы из базы. Причины могут пересекаться; это не количество уникальных инцидентов.");
    attention.classList.add("control-attention");
    controlRow(attention,"Ошибки ботов",d.errors,"Открыть каталог с фильтром",()=>load("admin_bots",{status:"error"}),true);
    controlRow(attention,"Расхождения платежей",f.payment_inconsistencies,"Сводка в финансовом центре",()=>load("admin_finance",{section:"payments",status:"issues"}),true);
    controlRow(attention,"Платежи с задержкой",f.delayed_payments,"Получены не менее часа назад",()=>load("admin_finance",{section:"payments",status:"received"}),true);
    controlRow(attention,"Долгие заявки на вывод",f.delayed_withdrawals,"Ожидают не менее 3 суток",()=>load("admin_finance",{section:"withdrawals",status:"pending"}),true);
    controlRow(attention,"Архив Boostly · сверка",f.boostly_review,"Сводка здесь; разбор в /admin в Telegram",()=>load("admin_finance",{section:"activity"}),true);
    if(![d.errors,f.payment_inconsistencies,f.delayed_payments,f.delayed_withdrawals,f.boostly_review].some(n=>n>0))
      attention.append(el("p","По этим пяти индикаторам открытых проблем нет.","control-ok good"));
    const finance=panel("Обязательства","Ориентир резерва не является фактическим остатком денежных средств.");
    finance.classList.add("control-finance");
    const amount=el("div",null,"control-reserve");amount.append(el("small","Баланс + зарезервированные выводы"),el("strong",f.reserve));
    finance.append(amount);
    kv(finance,"Заявок на вывод",f.pending_withdrawals);kv(finance,"К выплате по заявкам",f.pending_net);
    kv(finance,"Получено, не обработано",f.received_payments);
    finance.append(button("Открыть финансы →",()=>load("admin_finance"),"wide"));
    distribution(d);
    const operations=panel("Операционная очередь","Состояния и незавершённые задания по записям креатора, не проверка доступности Telegram.");
    operations.classList.add("control-operations");
    controlRow(operations,"Остановленные боты",d.stopped,"Остановка может быть намеренной",()=>load("admin_bots",{status:"stopped"}));
    controlRow(operations,"Без остатка хостинга",d.empty_hosting,"Включая VIP и бесплатный тариф; не признак долга",()=>load("admin_bots",{flag:"empty"}));
    controlRow(operations,"Задания в очереди",d.queue,"Незавершённые операции запуска и синхронизации",null);
    const crmPanel=panel("CRM · Клиенты","Состояния сопровождения и ограничения, записанные в CRM.");
    crmPanel.classList.add("control-crm");
    controlRow(crmPanel,"Приоритет",c.priority,"Клиенты с отметкой приоритета",()=>load("admin_clients",{stage:"priority"}));
    controlRow(crmPanel,"Нужна связь",c.followup,"Клиенты, которым требуется контакт",()=>load("admin_clients",{stage:"followup"}));
    controlRow(crmPanel,"Заказы на паузе",c.paused,"Персональное ограничение новых заказов",()=>load("admin_clients",{flag:"paused"}));
    controlRow(crmPanel,"Заблокированы",c.banned,"Ограниченные аккаунты",()=>load("admin_clients",{flag:"banned"}));
    const errors=panel("Боты с ошибками","До пяти записей с наибольшим ID. Подробности и операции остаются в существующих разделах.");
    errors.classList.add("control-errors");
    for(const bot of d.error_bots){
      const b=button("",()=>load("admin_bots",{q:bot.id,status:"error"}),"control-link control-bot");
      const copy=el("div",null,"control-copy");copy.append(el("strong",bot.username==="—"?`Бот #${bot.id}`:bot.username),el("small",`${bot.template} · #${bot.id}`));
      b.append(copy,el("span",bot.status,"bad"),el("span","›","control-arrow"));errors.append(b);
    }
    if(!d.error_bots.length)errors.append(el("p","Ботов в состоянии ошибки нет.","empty-state"));
    errors.append(button("Все боты с ошибками →",()=>load("admin_bots",{status:"error"}),"wide"));
    foldPanel(operations,"Операционная очередь",d.queue>0);
    foldPanel(crmPanel,"Клиенты и ограничения",c.followup>0);
    foldPanel(errors,"Боты с ошибками",d.errors>0);
    const all=button("Все разделы и поиск",()=>load("admin_sections"),"wide directory-link");
    summary.after(all);
  }

  function foldPanel(section,label,opened=false) {
    const details=el("details",null,"section-fold");
    details.open=opened;
    const heading=el("summary",label);
    section.before(details);
    section.querySelector("h2")?.remove();
    details.append(heading,section);
  }

  function renderDirectory() {
    if(!admin)return;
    const p=panel("Найти раздел","Платежи и выводы подтверждаются в /admin в Telegram.");
    const search=el("input");
    search.type="search";search.placeholder="Например, тарифы или выплаты";
    search.maxLength=72;search.value=directoryQuery;search.setAttribute("aria-label","Поиск по разделам");
    const grid=el("div",null,"control-grid directory-grid");
    const empty=el("p","Ничего не найдено. Попробуйте другое слово.","muted");
    empty.setAttribute("role","status");
    const reset=button("Сбросить поиск",()=>{search.value="";filter();search.focus();},"quiet");
    const normalize=value=>value.toLocaleLowerCase("ru").replace(/ё/g,"е");
    function filter(){
      directoryQuery=search.value;
      const terms=normalize(search.value).trim().split(/\s+/);
      grid.replaceChildren();
      for(const [key,detail,hints] of adminDirectory){
        const haystack=normalize([menu[key],detail,hints].join(" "));
        if(!terms.every(word=>haystack.includes(word)))continue;
        const b=button("",()=>{directoryTarget=key;load(key);},"control-shortcut");
        const copy=el("div",null,"control-copy");copy.append(el("strong",menu[key]),el("small",detail));
        b.append(navMark(key),copy);grid.append(b);
      }
      empty.hidden=grid.childElementCount>0;reset.hidden=!directoryQuery;
    }
    search.addEventListener("input",filter);
    p.append(search,reset,grid,empty);filter();
  }
  function render(d) {
    view.replaceChildren();
    if (active === "home") {
      const wallet=el("section",null,"wallet-hero");wallet.setAttribute("aria-label","Баланс кабинета");
      const brand=el("div",null,"wallet-brand"), logo=document.querySelector(".brand-mark svg").cloneNode(true);
      logo.classList.add("wallet-mark");brand.append(logo,el("span","DDDC / WALLET"));
      const balance=el("div",null,"wallet-main"), amount=el("strong",d.balance??"Нет данных","wallet-value");
      if(lastBalance!==null&&lastBalance!==d.balance)amount.classList.add("balance-change");lastBalance=d.balance??null;
      balance.append(el("span","Баланс кабинета","wallet-label"),amount);
      const available=el("div",null,"wallet-available");available.append(el("span","Доступно к выводу","wallet-label"),el("b",d.available??"Нет данных"));
      const earnings=button("",()=>load("earnings"),"wallet-link");earnings.append(el("span","Начисления"),navMark("arrow"));
      wallet.append(obsidianArtwork(),brand,balance,available,earnings);view.append(wallet);
      distribution(d);
      const p=el("section",null,"home-projects");p.append(el("h2","Рабочее пространство"));
      const actions=el("div",null,"project-grid");actions.append(projectAction("Мои боты","Управление", "bots",()=>load("bots"),"project-bots"),projectAction("Шаблоны","Каталог", "catalog",()=>load("catalog"),"project-catalog"));
      p.append(actions,el("p","Оплата и вывод — в чате. Оформление — в карточке бота.","status-note muted"));view.append(p);
    } else if (active === "admin_sections") {
      renderDirectory();
    } else if (active === "admin_home") {
      adminControl(d);
    } else if (active === "bots" || active === "admin_bots") {
      const a=active === "admin_bots", p=panel("Каталог", "Поиск, фильтрация и пагинация выполняются на сервере."); filters(p);
      if(a){
        renderAdminBots(p,d);
      }else{
        const g=el("div",null,"bot-grid");
        for(const b of d.items){
          const n=el("article",null,"bot-tile"), head=el("div",null,"bot-head"), icon=el("div",null,"bot-avatar");icon.append(navMark("bots"));
          const info=el("div",null,"bot-label");info.append(el("h3",b.username==="—"?`Бот #${b.id}`:b.username),el("small",`${b.template} · #${b.id}`));
          head.append(icon,info);n.append(head,el("div",b.status,b.status==="Запущен"?"state good":"state"));
          kv(n,"Хостинг",b.hosting);if(b.vip||b.for_sale) n.append(el("p",[b.vip?"VIP":"",b.for_sale?"На продаже":""].filter(Boolean).join(" · "),"muted"));
          n.append(button("Открыть карточку →",()=>{botListParams={...params};openBot(b.id);},"primary wide"));g.append(n);
        }
        if(!d.items.length)g.append(el("p","Нет ботов по выбранным условиям.","empty-state"));p.append(g);
      }
      pager(p,d);
    } else if (active === "admin_clients") {
      renderAdminClients(d);
    } else if (active === "catalog") {
      const p=panel("Каталог шаблонов", `Хостинг: ${d.hosting} в сутки. Заказ и оплата — через чат.`);
      const g=el("div",null,"items template-grid"); for(const [index,item] of d.items.entries()){
        const n=el("article",null,"item template-tile"), mark=el("div",null,"template-mark");
        const icon=templates.find(t=>t[0]===item.key)?.[0]||["clicker","refbot","starbot","microtasks","digishop"][index]||"catalog";
        mark.append(navMark(icon));n.append(mark,el("h3",item.title),el("p",item.description),el("div",item.price ?? "Цена не задана","amount"),el("p",item.available?"Доступен для заказа":"Новые заказы недоступны",item.available?"good":"bad"));g.append(n);
      } p.append(g);
    } else if (active === "earnings") {
      const p=panel(params.bot_id?`Заработок · бот #${params.bot_id}`:"Монетизация 2.0", "Локальные начисления владельцу, не банковские поступления. MGRAM: денежные сведения не определены."); periodControls(p,d.period);
      if(params.bot_id) p.append(button("Все мои начисления",()=>load("earnings",{period:d.period})));
      metrics(["Нетто начислений",d.net],["Начислено",d.credited],["Корректировки",d.penalties]);
      const c=d.center;
      if(c.trend)p.append(el("p",c.trend));
      if(c.points.length)analyticsChart(panel("Динамика по дням","Московское время · выберите день на графике"),c.points,["net_kop"],["Нетто"],true);
      const r=panel("Рекламные сети");table(r,["Сеть","Зачтено","Начислено","Корректировки","Нетто"],d.items.map(n=>[n.name,n.count,n.credited,n.penalties,n.net]));
      const sites=panel("Сеть Креатора",c.enabled?"Приём заданий открыт":"Приём заданий приостановлен");
      kv(sites,"Подключено из подходящих",c.connected+" / "+c.eligible);
      kv(sites,"Из них запущено",c.ready);kv(sites,"С включёнными ОП",c.op_count);
      sites.append(el("p","В Telegram откройте /network для настройки площадок и покупки ОП, /exchange для управления кампаниями.","muted"));
      kv(sites,"Сейчас на проверке · вне дохода",c.pending+" · "+c.amount);
      const advice=panel("Рекомендации");
      for(const tip of c.tips)advice.append(el("p",tip));
      if(c.top.length){
        const top=panel("Лидеры по доходу","До пяти ваших текущих ботов с положительным нетто. Выберите бота для детализации.");
        for(const row of c.top)top.append(button(row.label+" · "+row.net,()=>load("earnings",{bot_id:row.id,period:d.period}),"wide"));
      }
      if(d.holds.has_history){const h=panel("Boostly · архив удержаний", "Автоматическая обработка остановлена. История сохранена.");kv(h,"Ожидают оплаты сетью",d.holds.awaiting);kv(h,"На удержании",d.holds.held);kv(h,"Отменено",d.holds.cancelled);kv(h,"На сверке",d.holds.review);}
    } else if (active === "admin_finance") {
      renderFinance(d);
    } else if (active === "admin_networks") {
      const p=panel("Рекламные сети", "Статусы регистраций — текущие; начисления — за период. Не подтверждение доступности API или прибыли.");periodControls(p,d.period);
      table(p,["Сеть","Ожидают","Одобрены","Отклонены","Отключены","Зачтено","Начислено"],d.items.map(n=>[n.name,n.pending,n.approved,n.rejected,n.disabled,n.count,n.credited]));kv(p,"Регистрации MGRAM-рассылок",d.mgram_registrations);
      const n=d.network, box=panel("Сеть Креатора","Распределение средств за оплаченные задания");
      kv(box,"Площадки с ОП сейчас",d.op_sites);kv(box,"Подключено сейчас",n.sites);kv(box,"Оплачено заданий",n.count);kv(box,"Всего",n.total);
      kv(box,"Исполнителям",n.workers);kv(box,"Владельцам ботов",n.publishers);kv(box,"Комиссия платформы",n.fees);
    } else if (active === "admin_settings") {
      renderSettings(d);
    } else if (active === "admin_security") {
      renderSecurity(d);
    }
  }
  const securityStates={active:"Действует",revoked:"Нет доступа",expired:"Истёк",blocked:"Заблокирован / нет аккаунта",protected:"Защищён конфигурацией",
    ok:"Успешно",idle:"Нет работы",busy:"Выполняется",error:"Ошибка",stale:"Задержка",stopped:"Завершён",unknown:"Нет наблюдений",
    started:"Зарегистрирован",missing:"Файл отсутствует",unsafe:"Небезопасный файл",unreadable:"Не удалось проверить",unverified:"Не подтверждён",
    set:"Задано",unset:"Не задано"};
  const securityTone=state=>["active","ok","started","set"].includes(state)?"good":["error","stale","stopped","missing","unsafe","unreadable"].includes(state)?"bad":"muted";
  function ageLabel(n){return n===null||n===undefined?"Нет данных":n<60?`${n} сек.`:n<3600?`${Math.floor(n/60)} мин.`:`${Math.floor(n/3600)} ч. ${Math.floor(n%3600/60)} мин.`;}
  function renderSecurity(d){
    const p=panel("Security & Monitoring", "Доступ только главным администраторам. Локальные наблюдения, не внешняя проверка доступности.");
    p.classList.add("settings-hero","security-hero");
    const tabs=el("div",null,"settings-tabs");
    for(const [section,label] of [["monitor","Мониторинг"],["team","Команда"],["audit","Журнал"]]){
      const b=button(label,()=>load("admin_security",{section}),d.section===section?"primary":"");b.setAttribute("aria-pressed",String(d.section===section));tabs.append(b);
    }p.append(tabs);
    if(d.section==="team"){
      const totals=el("div",null,"settings-summary");totals.append(metric("Главные админы",d.admins),metric("Записи доступа",d.total));p.append(totals);
      kv(p,"Согласующий выводы",d.approver_configured?"Настроен":"Не задан");
      p.append(el("p","Четыре независимых права чтения в Telegram. Главные администраторы и согласующий управляются конфигурацией сервера. Выдача прав не открывает административный Mini App.","muted"));
      const form=el("div",null,"security-lookup"), label=el("label","Telegram ID сотрудника","field"), input=el("input");input.inputMode="numeric";input.maxLength=16;input.placeholder="ID пользователя";label.append(input);
      const open=()=>{if(!/^[1-9][0-9]{0,15}$/.test(input.value.trim())){setNotice("Введите корректный Telegram ID.",true);return;}openEditor("staff",input.value.trim());};
      input.addEventListener("keydown",e=>{if(e.key==="Enter")open();});form.append(label,button("Открыть",open,"primary"));p.append(form);
      const list=panel("Команда","Включая истёкшие и отозванные записи.");
      for(const row of d.items){const b=button("",()=>openEditor("staff",row.id),"settings-row");const copy=el("span",null,"settings-label");copy.append(el("strong",row.username==="—"?`#${row.id}`:row.username),el("small",`#${row.id} · ${row.roles.length} из 4 прав`));b.append(copy,el("b",securityStates[row.state]||"Нет данных",securityTone(row.state)));list.append(b);}
      if(!d.items.length)list.append(el("p","Делегированные права ещё не выдавались.","empty-state"));pager(list,d);
    }else if(d.section==="audit"){
      const filters=el("div",null,"security-lookup"), label=el("label","Категория","field"), select=el("select");
      for(const [key,name] of [["all","Все"],["access","Доступ"],["config","Настройки"],["clients","CRM"],["bots","Боты"],["finance","Финансы"],["operations","Уведомления"],["other","Прочие"]]){const opt=el("option",name);opt.value=key;select.append(opt);}select.value=d.category;label.append(select);filters.append(label,button("Применить",()=>load("admin_security",{section:"audit",category:select.value}),"primary"));p.append(filters);
      const log=panel("Журнал действий", "Записи общей админки и отдельного журнала команд Mini App. Содержимое целей и комментариев не передаётся в веб-панель.");
      for(const row of d.items){const item=el("div",null,"security-event"),copy=el("div",null,"settings-label");copy.append(el("strong",row.action),el("small",`Администратор #${row.actor} · ${financeDate(row.at)} UTC`),el("small",row.result));item.append(copy,el("span",row.source==="runtime"?"Mini App":"Общий","security-chip"));log.append(item);}
      if(!d.items.length)log.append(el("p","Записей нет.","empty-state"));pager(log,d);
    }else{
      const summary=el("div",null,"settings-summary");summary.append(metric("Локальные сигналы",d.telemetry?d.issues.length:null,d.issues.length?"bad":""),metric("Очередь",d.queue.total));p.append(summary);
      kv(p,"Снимок",financeDate(d.observed_at)+" UTC");if(!d.telemetry)p.append(el("p","Телеметрия недоступна.","muted"));
      const alerts=panel("Системные уведомления","Существующие уведомления об устойчивых локальных сигналах в личном чате главных администраторов.");kv(alerts,"Доставка",d.alerts?"Включена":"Выключена",d.alerts?"good":"muted");alerts.append(button("Настроить уведомления →",()=>openEditor("alerts","diagnostics"),"wide"));
      const signals=panel("Требуют внимания","Сигналы фоновых циклов и локальных прокси. Отсутствие сигналов не подтверждает исправность всех сервисов.");
      for(const issue of d.issues)signals.append(el("p",issue,"security-signal bad"));if(!d.issues.length)signals.append(el("p",d.telemetry?"По текущему снимку открытых локальных сигналов нет.":"Нет наблюдений.","muted"));
      const fleet=panel("Процессы и задачи ботов","Наблюдения супервизора; не проверка доставки сообщений Telegram.");
      if(d.fleet){const g=el("div",null,"settings-summary");g.append(metric("Запущены локально",d.fleet.live),metric("Должны работать",d.fleet.desired));fleet.append(g);kv(fleet,"Записано как запущенные",d.fleet.recorded_running);kv(fleet,"Желаемые без процесса",d.fleet.missing,d.fleet.missing?"bad":"");kv(fleet,"Локальные вне желаемых",d.fleet.unexpected,d.fleet.unexpected?"bad":"");kv(fleet,"Запущены в БД, нет процесса",d.fleet.recorded_missing,d.fleet.recorded_missing?"bad":"");}
      else fleet.append(el("p",d.shared?"Нет свежего снимка общего worker.":"Нет наблюдений супервизора.","muted"));if(d.shared)kv(fleet,"Возраст снимка worker",ageLabel(d.shared_age));fleet.append(button("Каталог ботов →",()=>load("admin_bots"),"wide"));
      const jobs=panel("Фоновые циклы","Последние наблюдения текущего процесса. После перезапуска история в памяти начинается заново.");
      for(const j of d.jobs){const row=el("div",null,"security-event"),copy=el("div",null,"settings-label");copy.append(el("strong",j.title),el("small",`Последний цикл: ${ageLabel(j.age)} · ошибок: ${j.failures}`),el("small",`Последний успех: ${ageLabel(j.success_age)}`));row.append(copy,el("b",securityStates[j.state]||"Нет данных",securityTone(j.state)));jobs.append(row);}if(!d.jobs.length)jobs.append(el("p","Нет наблюдений.","muted"));
      const queue=panel("Очередь запуска и настроек","До восьми старейших незавершённых заданий.");kv(queue,"Запуск",d.queue.start);kv(queue,"Синхронизация",d.queue.sync);kv(queue,"Возраст старейшей записи",ageLabel(d.queue.oldest_age));for(const row of d.queue.items)kv(queue,`Бот #${row.bot_id} · ${row.action}`,financeDate(row.at)+" UTC");
      const listeners=panel("Локальные прокси и вебхуки","Регистрация слушателя и проверка типа/прав сокета не являются активным сетевым тестом.");
      for(const s of d.sockets)kv(listeners,s.name,securityStates[s.state]||"Нет данных",securityTone(s.state));if(d.listeners)for(const [key,value] of Object.entries(d.listeners))kv(listeners,key==="lavepay_webhook"?"LavePay webhook":"Вебхук отписок",value?"Зарегистрирован":"Нет регистрации",value?"good":"muted");if(!d.telemetry)listeners.append(el("p","Нет наблюдений.","muted"));
      const providers=panel("Интеграции · наблюдения","Без сетевых запросов и секретных значений. Последний результат не подтверждает текущую доступность API.");
      for(const item of d.providers){const row=el("div",null,"security-provider");row.append(el("h3",item.name));for(const key of item.keys)kv(row,key.label,securityStates[key.state]||"Нет данных",securityTone(key.state));if(item.approved!==null)kv(row,"Одобрено подключений",item.approved);kv(row,"Последнее наблюдение",item.observation?`${securityStates[item.observation.state]} · ${ageLabel(item.observation.age)}`:"Нет данных");providers.append(row);}if(!d.providers.length)providers.append(el("p","Нет наблюдений.","muted"));
    }
  }
  async function openStaffEditor(target){
    const seq=++serial;pending?.abort();setBack(()=>load("admin_security",params));view.replaceChildren();setNotice("Загрузка карточки…");topOfPage();
    try{
      const d=await manage({op:"inspect",kind:"staff",target});if(seq!==serial)return;setNotice("");
      const p=panel(d.title,d.username);p.append(button("← Команда",()=>load("admin_security",params)));kv(p,"Статус",securityStates[d.state]||"Нет данных",securityTone(d.state));kv(p,"Срок",d.mask?d.until===null?"Бессрочно":financeDate(d.until)+" UTC":"—");
      if(!d.editable){p.append(el("p","Этот аккаунт управляется конфигурацией сервера.","muted"));return;}
      p.append(el("p","Только делегированные права чтения; без доступа к управлению платформой, ключам, платежам и выплатам.","muted"));
      const box=el("div",null,"security-permissions"), checks=[];
      for(const permission of d.permissions){const label=el("label",null,"security-permission"), check=el("input");check.type="checkbox";check.checked=Boolean(d.effective_mask&permission.bit);check.disabled=!d.can_grant;checks.push([check,permission.bit]);label.append(check,el("span",permission.label));box.append(label);}p.append(box);
      if(d.can_grant){const label=el("label","Срок доступа","field"), select=el("select");for(const [key,name] of [...(d.can_keep?[["keep","Сохранить текущий срок"]]:[]),["1d","1 сутки"],["7d","7 суток"],["30d","30 суток"],["forever","Бессрочно"]]){const opt=el("option",name);opt.value=key;select.append(opt);}select.value=d.can_keep?"keep":"7d";label.append(select);p.append(label);
        p.append(button("Предпросмотр",()=>{const mask=checks.reduce((n,[check,bit])=>n+(check.checked?bit:0),0);if(!mask){setNotice("Выберите хотя бы одно право или отзовите доступ.",true);return;}previewEditor("staff",target,d.revision,{action:"grant",value:`${mask}:${select.value}`});},"primary wide"));}
      if(d.mask)p.append(button("Отозвать права",()=>previewEditor("staff",target,d.revision,{action:"revoke",value:""}),"danger wide"));
      const log=panel("История","Все изменения прав записываются в существующий общий журнал.");log.append(button("Журнал доступа →",()=>load("admin_security",{section:"audit",category:"access"}),"wide"));
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Команда",()=>load("admin_security",{section:"team"})));}
  }
  function renderSettings(d) {
    const p=panel("Настройки платформы", "Единые правила и тарифы Telegram и Mini App.");p.classList.add("settings-hero");
    const tabs=el("div",null,"settings-tabs");
    for(const [key,label] of [["tariffs","Тарифы"],["policy","Допуск"],["integrations","Интеграции"]]) {
      const b=button(label,()=>{settingsTab=key;view.replaceChildren();renderSettings(d);topOfPage();},settingsTab===key?"primary":"");
      b.setAttribute("aria-pressed",String(settingsTab===key));tabs.append(b);
    }
    p.append(tabs,button("Безопасность и мониторинг →",()=>load("admin_security"),"wide"));
    if(settingsTab==="tariffs") {
      const summary=el("div",null,"settings-summary");
      summary.append(metric("Тарифы",d.tariffs.reduce((n,g)=>n+g.items.length,0)),metric("Группы",d.tariffs.length));p.append(summary);
      p.append(el("p","Изменения могут повлиять на будущие расчёты. Перед сохранением проверьте сумму и единицу.","muted"));
      for(const group of d.tariffs) {
        const section=panel(group.title);section.classList.add("settings-group");
        for(const item of group.items) {
          const b=el("button",null,"settings-row");b.type="button";
          const label=el("span",null,"settings-label");label.append(el("strong",item.title),el("small",item.source));
          const value=el("span",null,"settings-value");value.append(el("b",item.current),el("span","›","settings-chevron"));
          b.append(label,value);b.addEventListener("click",()=>{haptic("light");openEditor("tariff",item.key);});section.append(b);
        }
      }
    } else if(settingsTab==="policy") {
      p.append(el("p","Глобальный запрет имеет приоритет. Пауза не отменяет действующие заказы или заявки.","muted"));
      const ruleGroup=(title,rules,price)=>{
        const section=panel(title,price);section.classList.add("settings-group");
        for(const r of rules) {
          const b=el("button",null,"settings-row");b.type="button";
          const label=el("span",null,"settings-label");label.append(el("strong",r.name));
          const value=el("span",null,"settings-value");value.append(el("b",r.allowed?"Разрешено":"Пауза",r.allowed?"good":"bad"),el("span","›","settings-chevron"));
          b.append(label,value);b.addEventListener("click",()=>openEditor("policy",r.key));section.append(b);
        }
      };
      ruleGroup("Глобальные правила",d.global_rules);
      for(const item of d.items)ruleGroup(item.title,item.rules,item.price??"Цена не задана");
    } else {
      p.append(el("p","Только наличие конфигурации, не проверка доступности API. Ключи редактируются в защищённом меню /admin в Telegram.","muted"));
      const section=panel("Подключения");section.classList.add("settings-group");
      for(const item of d.integrations) {
        const row=el("div",null,"settings-row");const label=el("span",null,"settings-label");
        label.append(el("strong",item.title),el("small",item.source));
        const status=el("b",item.unknown?"Нет данных":item.present?"Задано":"Не задано",item.unknown?"muted":item.present?"good":"muted");
        row.append(label,status);section.append(row);
      }
    }
  }
  const READ_TIMEOUT = 25000, COMMAND_TIMEOUT = 180000;
  async function requestJson(path,body,controller,timeout) {
    let timer;
    try {
      // Race the complete response, including body parsing. Abort when supported;
      // do not retry mutations, whose server-side outcome may already be committed.
      const limit=new Promise((_,reject)=>{timer=setTimeout(()=>{
        reject(new Error("Request timeout"));controller.abort();
      },timeout);});
      const request=(async()=>{
        const response=await fetch(path,{method:"POST",credentials:"omit",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify({...body,init_data:tg.initData}),signal:controller.signal});
        return {response,result:await response.json()};
      })();
      return await Promise.race([request,limit]);
    } finally {clearTimeout(timer);}
  }
  async function endpoint(path,body) {
    const timeout=body.op==="confirm"?COMMAND_TIMEOUT:READ_TIMEOUT;
    const {response,result}=await requestJson(path,body,new AbortController(),timeout);
    if(!response.ok){const error=new Error(result.error||"Запрос отклонён.");error.status=response.status;throw error;}
    return result;
  }
  const manage = body => endpoint("manage",body);
  const runtime = body => endpoint("runtime",body);
  const adminRuntime = body => endpoint("admin-runtime",body);
  function editorError(error, seq) {
    if(seq!==serial)return;
    if(error.status===401||error.status===403){setDirty(false);setBack(null);admin=false;directoryTarget="";directoryQuery="";lastBalance=null;active="home";params={};view.replaceChildren();nav.replaceChildren();$("mode").hidden=true;$("refresh").hidden=true;$("title").textContent="Вход в кабинет";}
    setNotice(error.status?error.message:"Результат запроса неизвестен. Обновите карточку перед повтором.",true);
  }
  function financeDate(stamp) {
    const date=new Date(stamp*1000);
    return Number.isFinite(stamp)&&stamp>0&&Number.isFinite(date.getTime())?date.toISOString().slice(0,16).replace("T"," "):"Нет данных";
  }
  function cashChart(parent,rows){
    const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 360 172");svg.setAttribute("aria-hidden","true");svg.classList.add("cash-chart");
    function shape(tag,attrs,text=null){const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(text!==null)n.textContent=text;svg.append(n);return n;}
    for(const y of [20,62,104,146])shape("line",{x1:8,y1:y,x2:352,y2:y,class:"cash-grid"});
    const step=344/Math.max(1,rows.length);
    rows.forEach((row,i)=>{
      const center=8+step*(i+.5);
      for(const [j,key] of ["incoming","outgoing"].entries()){
        const item=row[key],x=center+(j===0?-14:2),cls=`cash-bar cash-${key}${item.known<item.total?" cash-partial":""}`;
        if(!Number.isFinite(item.bar)){
          shape("text",{x:x+6,y:144,class:"cash-empty","text-anchor":"middle"},"—");continue;
        }
        const height=Math.min(1000,Math.max(0,item.bar))*126/1000;
        if(height===0){shape("line",{x1:x,y1:145,x2:x+12,y2:145,class:`cash-zero cash-${key}`});continue;}
        shape("rect",{x,y:146-height,width:12,height,rx:Math.min(3,height/2),class:cls});
      }
      shape("text",{x:center,y:165,class:"cash-axis","text-anchor":"middle"},`${row.month.slice(5)}.${row.month.slice(2,4)}`);
    });parent.append(svg,el("small","Относительная шкала · точные суммы ниже. Контур — неполные данные; тире — нет данных.","cash-caption"));
  }
  function renderFinance(d) {
    const tabs=[["overview","Сводка"],["payments","Платежи"],["withdrawals","Выводы"],["reconcile","Сверка"],["activity","Начисления"]];
    const open=(section,more={})=>load("admin_finance",{month:d.month,section,...more});
    const header=el("section",null,"finance-header");header.setAttribute("aria-label","Финансовый центр");
    header.append(el("p","Отчёты · операции в Telegram.","muted finance-context"));view.append(header);
    const tabbar=el("div",null,"finance-tabs");tabbar.setAttribute("role","group");tabbar.setAttribute("aria-label","Раздел финансов");
    for(const [key,label] of tabs){const b=button(label,()=>open(key),d.section===key?"active":"");b.setAttribute("aria-pressed",String(d.section===key));tabbar.append(b);}
    header.append(tabbar);
    const f=el("div",null,"filters finance-period"), l=el("label","Месяц UTC","field"), m=el("input");
    m.type="month";m.value=d.month;m.min="2000-01";m.max=d.current_month;l.append(m);
    const monthLoad=month=>load("admin_finance",{month,section:d.section,...(d.status?{status:d.status}:{})});
    function shift(offset){const [y,n]=d.month.split("-").map(Number), index=y*12+n-1+offset;return `${Math.floor(index/12)}-${String(index%12+1).padStart(2,"0")}`;}
    const prev=button("←",()=>monthLoad(shift(-1)));prev.setAttribute("aria-label","Предыдущий месяц");prev.disabled=d.month==="2000-01";
    const next=button("→",()=>monthLoad(shift(1)));next.setAttribute("aria-label","Следующий месяц");next.disabled=d.month===d.current_month;
    m.addEventListener("change",()=>{if(m.value&&m.checkValidity())monthLoad(m.value);});
    f.append(l,prev,next);header.append(f);
    if(d.month===d.current_month)header.append(el("small","Текущий месяц ещё не завершён."));
    if(d.section==="overview"){
      const last=d.trend[d.trend.length-1], hero=el("section",null,"finance-hero"), top=el("div",null,"finance-hero-top");
      top.append(el("small","ДЕНЕЖНЫЙ ПОТОК · РУЧНАЯ СВЕРКА"),el("strong",d.net??"Не заполнен","finance-big"),
        el("span",`${10-d.missing} из 10 статей заполнено · ${d.month}`,"muted"));
      const completion=el("progress");completion.max=10;completion.value=10-d.missing;completion.setAttribute("aria-label","Заполненные статьи сверки");
      top.append(completion);hero.append(top);
      const parts=el("div",null,"finance-hero-parts");
      parts.append(metric(`Поступления · ${last.incoming.known}/${last.incoming.total}`,last.incoming.amount,last.incoming.known===last.incoming.total?"good":""),
        metric(`Расходы · ${last.outgoing.known}/${last.outgoing.total}`,last.outgoing.amount));hero.append(parts);view.append(hero);
      const chart=panel("Динамика за 6 месяцев", "Известные суммы из ручной сверки. Неполные статьи отмечены; отсутствующие данные не рисуются как ноль. Это не прибыль.");
      const legend=el("div",null,"finance-legend");legend.append(el("span","Поступления","legend-in"),el("span","Расходы","legend-out"));chart.append(legend);cashChart(chart,d.trend);
      for(const row of d.trend){const item=el("div",null,"finance-month"),title=el("div",null,"finance-month-title");
        title.append(el("b",row.month),el("small",row.net===null?"Итог не заполнен":`Поток: ${row.net}`));item.append(title);
        for(const [key,label] of [["incoming","Поступления"],["outgoing","Расходы"]]){const data=row[key],bar=el("div",null,"finance-bar");
          const detail=el("div",null,"finance-bar-label");detail.append(el("small",`${label} · ${data.known}/${data.total}`),el("b",data.amount??"Нет данных"));bar.append(detail);
          item.append(bar);
        }chart.append(item);
      }
      const signals=panel("Требуют внимания", "Текущее состояние независимо от выбранного месяца.");const fs=d.signals;
      controlRow(signals,"Расхождения платежей",fs.payment_inconsistencies,"Проверить локальные записи",()=>open("payments",{status:"issues"}),true);
      controlRow(signals,"Полученные платежи",fs.received_payments,`Из них с задержкой от часа: ${fs.delayed_payments}`,()=>open("payments",{status:"received"}),true);
      controlRow(signals,"Открытые заявки на вывод",fs.pending_withdrawals,`От 3 суток: ${fs.delayed_withdrawals} · к выплате ${fs.pending_net}`,()=>open("withdrawals",{status:"pending"}),true);
      controlRow(signals,"Архив Boostly · сверка",fs.boostly_review,"Текущий счётчик; детали обработки в Telegram",()=>open("activity"),true);
      const o=d.obligations,h=panel("Обязательства · сейчас","Ориентир резерва — положительные балансы + уже списанная брутто-сумма открытых выводов. Не остаток на счетах.");
      h.append(metric("Ориентир резерва",d.reserve));kv(h,`Положительные балансы · ${o.positive_users} клиентов`,o.user_balances);
      kv(h,`Отрицательные балансы · ${o.negative_users} клиентов (модуль)`,o.negative_balances);kv(h,"Открытые выводы · брутто",o.pending_gross);
      kv(h,"Открытые выводы · нетто",fs.pending_net);kv(h,`Остатки хостинга · ${o.hosting_bots} ботов (отдельно)`,o.hosting);
      kv(h,"Полученные платежи с согласованной суммой",o.received_known);kv(h,"Boostly · ожидают оплаты",o.boostly_waiting);kv(h,"Boostly · на удержании",o.boostly_held);
      const r=panel("Статьи денежной сверки");table(r,["Статья","Тип","Сумма"],d.items.map(i=>[i.name,i.direction,i.amount]));r.append(button("Сверить с выписками →",()=>open("reconcile"),"wide"));
      return;
    }
    function statusFilters(parent,values){const bar=el("div",null,"pills");for(const [key,label] of values){const b=button(label,()=>open(d.section,{status:key}),d.status===key?"active":"");b.setAttribute("aria-pressed",String(d.status===key));bar.append(b);}parent.append(bar);}
    if(d.section==="payments"){
      const p=panel("Платёжные записи","Локальная БД, не банковская выписка. Полученные и проблемные платежи — вся текущая очередь, проведённые — за выбранный месяц.");
      statusFilters(p,[["ledger","Реестр"],["received","Получены"],["applied","Обработаны"],["issues","Расхождения"]]);
      const scope=d.scope==="current"?"Вся текущая очередь":d.month; p.append(el("small",scope));
      if(d.status==="ledger"){
        p.append(metric("Записано платежей",d.amount));table(p,["UTC","Клиент ID","Источник","Сумма"],d.items.map(r=>[financeDate(r.at),r.user_id,r.source,r.amount]));
      }else if(d.status==="issues"){
        table(p,["Локальный ID","Клиент ID","UTC","Причина"],d.items.map(r=>[r.id,r.user_id,financeDate(r.at),r.kind==="invoice"?"Получен счёт без задания":"Несогласованная запись"]));
      }else{
        table(p,["Локальный ID","Клиент ID","UTC","Сумма","Состояние"],d.items.map(r=>[r.id,r.user_id,financeDate(r.at),r.amount,r.mismatch?"Расхождение":r.delayed?"От 1 часа":d.status==="received"?"Ожидает обработки":"Обработан"]));
      }pager(p,d);return;
    }
    if(d.section==="withdrawals"){
      const p=panel("Заявки на вывод","Открытые заявки — все даты. Остальные фильтры — месяц создания, а не фактической выплаты. Суммы заявок не подтверждают банковский расход.");
      statusFilters(p,[["pending","Открытые"],["all","Все"],["paid","Выплачены"],["rejected","Отклонены"]]);
      p.append(el("small",d.scope==="current"?"Все открытые заявки":d.month));const totals=el("div",null,"finance-hero-parts");totals.append(metric("Брутто заявок",d.gross),metric("Нетто заявок",d.net));p.append(totals);
      const labels={pending:"Ожидает",paid:"Выплачена",rejected:"Отклонена"};
      table(p,["ID / клиент","Создана UTC","Решена UTC","Брутто","Комиссия","Нетто","Статус"],d.items.map(r=>[`${r.id} / ${r.user_id}`,financeDate(r.at),financeDate(r.resolved_at),r.gross,r.fee,r.net,labels[r.status]+(r.delayed?" · от 3 суток":"")]));pager(p,d);return;
    }
    if(d.section==="reconcile"){
      const p=panel("Сравнение с выписками","Импортированные записи могут быть неполными. Разница = импорт минус ручная сумма, только при наличии обоих источников. Аннулированные записи не учитываются в сумме.");
      table(p,["Статья","Ручная сумма","Импорт","Записей / аннулировано","Разница"],d.items.map(r=>[`${r.name} · ${r.direction==="in"?"приход":"расход"}`,r.manual,r.imported,`${r.active} / ${r.voided}`,r.difference]));
      const h=panel("История ручной сверки","Общий журнал Telegram. Неизвестная сумма отличается от явного нуля.");
      table(h,["UTC","Админ ID","Статья","Было","Стало"],d.history.items.map(r=>[financeDate(r.at),r.admin_id,r.name,r.previous,r.amount]));pager(h,d.history);return;
    }
    if(d.section==="activity"){
      metrics(["Начислено владельцам",d.credited],["Списания за отписки",d.penalties],["Нетто начислений",d.net]);
      const p=panel("Локальные начисления по сетям","По датам операций и списаний. Не выручка креатора, не банковские поступления.");
      table(p,["Сеть","Операций","Начислено","Списаний","Списано","Нетто"],d.items.map(r=>[r.name,r.count,r.credited,r.penalty_count,r.penalties,r.net]));
      const b=panel("Boostly · наблюдения в USD","По датам оплаты сетью. Суммы в USD не конвертируются в ₽ и не складываются с начислениями.");
      kv(b,`Оплаченные · ${d.boostly.paid_count}`,d.boostly.paid);kv(b,`На сверке / отменены · ${d.boostly.review_count}`,d.boostly.review);
      const mgram=panel("MGRAM","Текущее число регистраций рассылок, не число выполненных заданий. Доход от рассылок не предоставлен API.");kv(mgram,"Регистрации",d.mgram_registrations);mgram.append(button("Состояние рекламных сетей →",()=>load("admin_networks"),"wide"));
    }
  }

  function clientDate(stamp){return Number.isFinite(stamp)&&stamp>0?new Date(stamp*1000).toLocaleString("ru-RU"):"Нет данных";}
  function clientHeading(u){return u.username==="—"?`Клиент #${u.id}`:u.username;}
  function clientBadges(parent,u){
    const group=el("div",null,"crm-tags");
    group.append(el("span",u.stage,u.stage==="Приоритет"?"crm-tag priority":"crm-tag"));
    if(u.paused)group.append(el("span","Заказы на паузе","crm-tag priority"));
    if(u.banned)group.append(el("span","Заблокирован","crm-tag blocked"));
    parent.append(group);
  }
  function renderAdminClients(d){
    const p=panel("CRM Center", "Сегменты клиентов, статусы сопровождения и персональный допуск новых заказов.");
    filters(p,true);
    p.append(el("p",`Найдено: ${d.total} · на странице ${d.items.length}`,"muted"));
    const g=el("div",null,"bot-grid crm-grid");
    for(const u of d.items){
      const n=el("article",null,"bot-tile crm-tile"),head=el("div",null,"bot-head"),avatar=el("div",null,"bot-avatar");avatar.append(navMark("clients"));
      const info=el("div",null,"bot-label");info.append(el("h3",clientHeading(u)),el("small",`ID ${u.id}`));head.append(avatar,info);n.append(head);clientBadges(n,u);
      kv(n,"Боты",u.bots);kv(n,"Запущены",u.running);kv(n,"С ошибками",u.errors,u.errors?"bad":"");kv(n,"VIP",u.vip);
      const actions=el("div",null,"admin-tile-actions");actions.append(button("Открыть профиль",()=>{adminClientListParams={...params};openAdminClient(u.id);},"primary"));
      if(u.bots)actions.append(button("Боты",()=>load("admin_bots",{owner_id:u.id})));n.append(actions);g.append(n);
    }
    if(!d.items.length)g.append(el("p","Нет клиентов по выбранным условиям.","empty-state"));p.append(g);pager(p,d);
  }
  async function openAdminClient(id,page=0){
    const seq=++serial;pending?.abort();active="admin_client_card";params={client_id:id,page};navigation();topOfPage();
    view.replaceChildren();setNotice("Загрузка профиля…");$("refresh").hidden=false;
    try{
      const d=await manage({op:"crm_profile",target:id,page});if(seq!==serial)return;setNotice("");params.page=d.history.page;
      const profile=panel(clientHeading(d),`Клиент · #${d.id}`);profile.classList.add("crm-profile","bot-identity");
      const identity=el("div",null,"identity-mark");identity.append(navMark("clients"));profile.prepend(identity);
      profile.append(button("← Клиенты",()=>load("admin_clients",adminClientListParams)));clientBadges(profile,d);
      kv(profile,"Регистрация",clientDate(d.created_at));kv(profile,"Последнее изменение CRM",clientDate(d.last_change));
      kv(profile,"Доступ к аккаунту",d.banned?"Ограничен":"Активен",d.banned?"bad":"good");
      kv(profile,"Версия карточки",d.revision);
      metrics(["Всего ботов",d.bots.total],["Запущены по БД",d.bots.running],["Ошибки",d.bots.errors,d.bots.errors?"bad":""],["VIP",d.bots.vip]);
      const portfolio=panel("Портфель ботов", "Текущие боты клиента. Остатки хостинга — не баланс кабинета, статусы — по БД.");
      kv(portfolio,"Всего на хостинге",d.bots.hosting);
      for(const b of d.bots.recent){
        const row=el("div",null,"control-row"),label=el("div",null,"control-copy");
        label.append(el("strong",b.username==="—"?`Бот #${b.id}`:b.username),el("small",`${b.template} · ${b.status} · ${b.hosting}`));
        const open=button("",()=>{adminBotListParams={owner_id:d.id};openAdminBot(b.id);},"control-link");open.append(label,el("span","›","control-arrow"));row.append(open);portfolio.append(row);
      }
      if(!d.bots.total)portfolio.append(el("p","У клиента пока нет ботов.","muted"));
      portfolio.append(button(`Все боты (${d.bots.total}) →`,()=>load("admin_bots",{owner_id:d.id}),"wide"));
      const admission=panel("Ограничения заказов", "Правила допуска, а не гарантия покупки. Цена, токен и прочие проверки выполняются при заказе.");
      kv(admission,"Персональное правило",d.paused?"Пауза":"Разрешено",d.paused?"bad":"good");
      kv(admission,"Глобальное правило",d.global_orders?"Разрешено":"Пауза",d.global_orders?"good":"bad");
      for(const t of d.templates)kv(admission,t.title,t.allowed?"Допущен":"Ограничен",t.allowed?"good":"bad");
      if(d.protected)admission.append(el("p","Защищённый аккаунт: новую персональную паузу установить нельзя.","muted"));
      const editor=panel("Управление клиентом", "Выберите действие. Изменения подтверждаются и сохраняются в общем журнале Telegram и Mini App.");
      for(const [type,label] of [["stage","CRM-статус"],["orders","Новые заказы"],["note","Отметка обращения"]]){
        const opts=d.options.filter(o=>o.action===type);if(!opts.length)continue;
        const f=el("div",null,"filters crm-editor-group"),l=el("label",label,"field"),s=el("select");s.setAttribute("aria-label",label);
        for(const [i,opt] of opts.entries()){const o=el("option",opt.label);o.value=String(i);s.append(o);}l.append(s);
        f.append(l,button("Предпросмотр",()=>previewEditor("crm",d.id,d.revision,opts[Number(s.value)]),type==="orders"&&!d.paused?"danger":"primary"));editor.append(f);
      }
      const h=panel("История CRM", "Статусы, изменения допуска и структурированные отметки. Не история платежей или личной переписки.");
      for(const r of d.history.items){
        const event=el("div",null,"crm-event"),top=el("div",null,"crm-event-top");top.append(el("strong",r.action),el("small",clientDate(r.at)));event.append(top);
        event.append(el("p",r.old==="—"?r.new:`${r.old} → ${r.new}`),el("small",`Администратор #${r.actor} · версия ${r.revision}`));h.append(event);
      }
      if(!d.history.total)h.append(el("p","История пока пуста.","muted"));
      const paging=el("div",null,"pager");const prev=button("← Новее",()=>openAdminClient(id,d.history.page-1)),next=button("Старее →",()=>openAdminClient(id,d.history.page+1));
      prev.disabled=d.history.page===0;next.disabled=d.history.page+1>=d.history.pages;
      paging.append(prev,el("span",`${d.history.page+1} / ${d.history.pages} · ${d.history.total} записей`,"muted"),next);h.append(paging);
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Клиенты",()=>load("admin_clients",adminClientListParams)));}
  }
  function renderAdminBots(parent,d){
    const selection=new Set(), toggles=[]; const toolbar=el("div",null,"admin-batch-bar");
    const count=el("b","Выбрано 0 / 8"); count.setAttribute("aria-live","polite");
    const batch=button("Перезапустить выбранные",()=>{adminBotListParams={...params};previewAdminBots([...selection],"restart");},"primary");
    const reset=button("Снять выбор",()=>{selection.clear();sync();});
    function sync(){count.textContent=`Выбрано ${selection.size} / 8`;batch.disabled=!selection.size;reset.disabled=!selection.size;
      for(const [b,id] of toggles){const on=selection.has(id);b.textContent=on?"✓ Выбран":"Выбрать";b.setAttribute("aria-pressed",String(on));b.classList.toggle("active",on);b.disabled=!on&&selection.size>=8;}}
    toolbar.append(count,batch,reset);parent.append(toolbar,el("p","Выбор на текущей странице. Только работающие боты вне продажи; условия повторно проверяются сервером.","muted"));
    const g=el("div",null,"bot-grid admin-bot-grid");
    for(const b of d.items){
      const n=el("article",null,"bot-tile"),head=el("div",null,"bot-head"),avatar=el("div",null,"bot-avatar");avatar.append(navMark("bots"));
      const info=el("div",null,"bot-label");info.append(el("h3",b.username==="—"?`Бот #${b.id}`:b.username),el("small",`${b.template} · #${b.id}`));
      head.append(avatar,info);n.append(head,el("div",b.status,b.status==="Запущен"?"state good":b.status==="Ошибка"?"state bad":"state"));
      kv(n,"Владелец",`#${b.owner_id}`);kv(n,"Хостинг",b.hosting);
      if(b.vip||b.for_sale)n.append(el("p",[b.vip?"VIP":"",b.for_sale?"На продаже":""].filter(Boolean).join(" · "),"muted"));
      const actions=el("div",null,"admin-tile-actions");actions.append(button("Карточка",()=>{adminBotListParams={...params};openAdminBot(b.id);},"primary"));
      if(b.selectable){const toggle=button("Выбрать",()=>{if(selection.has(b.id))selection.delete(b.id);else if(selection.size<8)selection.add(b.id);sync();});
        toggle.setAttribute("aria-label",`Выбор бота #${b.id}`);toggles.push([toggle,b.id]);actions.append(toggle);}
      n.append(actions);g.append(n);
    }
    if(!d.items.length)g.append(el("p","Нет ботов по выбранным условиям.","empty-state"));parent.append(g);sync();
  }
  async function openAdminBot(id){
    const seq=++serial;pending?.abort();active="admin_bot_card";params={bot_id:id};navigation();topOfPage();
    view.replaceChildren();setNotice("Загрузка карточки…");$("refresh").hidden=false;
    try{
      const d=await adminRuntime({op:"inspect",bot_id:id});if(seq!==serial)return;setNotice("");
      const p=panel(d.username==="—"?`Бот #${id}`:d.username,`${d.template} · #${id}`);p.classList.add("bot-identity");
      const identity=el("div",null,"identity-mark");identity.append(navMark("bots"));p.prepend(identity);
      p.append(button("← Каталог ботов",()=>load("admin_bots",adminBotListParams)));
      kv(p,"Статус в БД",d.status,d.status==="Запущен"?"good":d.status==="Ошибка"?"bad":"");
      kv(p,"Режим работы",d.desired?"Должен работать":"Остановлен");
      kv(p,"Наблюдение супервизора",d.live===null?"Нет свежих данных":d.live?"Запущен":"Не запущен");
      kv(p,"Тип запуска",d.shared===null?"Нет данных":d.shared?"Общий worker":"Отдельный процесс");
      kv(p,"Заданий в очереди",d.pending_jobs,d.pending_jobs?"bad":"");
      if(d.uncertain)p.append(el("p","Ответ worker потерян. Не повторяйте команду до проверки и штатного перезапуска креатора.","bad"));
      if(d.for_sale)p.append(el("p","Бот на продаже — команды недоступны.","muted"));
      if(d.owner_blocked)p.append(el("p","Доступ владельца ограничен: запуск и перезапуск недоступны.","bad"));
      const actions=el("div",null,"runtime-actions");
      for(const opt of d.options){const b=button(opt.label,()=>previewAdminBots([id],opt.action,id),opt.action==="stop"?"danger":"primary");b.disabled=!opt.enabled;actions.append(b);}p.append(actions);
      metrics(["Пользователи",d.users],["Активны сегодня",d.active_today],["Остаток хостинга",d.hosting],["Дни по тарифу",d.free_hosting?"Бесплатно":d.hosting_days]);
      const billing=panel("Хостинг и владелец","Расчёт дней по текущему тарифу — ориентир, не дата отключения. Активность без владельца; нет данных ≠ 0.");
      kv(billing,"Тариф в сутки",d.hosting_price);kv(billing,"VIP",d.vip?"Да":"Нет");kv(billing,"На продаже",d.for_sale?"Да":"Нет");
      kv(billing,"Следующее списание",d.next_charge_at?new Date(d.next_charge_at*1000).toLocaleString("ru-RU"):"Нет данных");kv(billing,"ID владельца",d.owner_id);
      billing.append(button("CRM владельца →",()=>{adminClientListParams={q:d.owner_id};openAdminClient(d.owner_id);},"wide"),button("Все боты владельца →",()=>load("admin_bots",{owner_id:d.owner_id}),"wide"));
      const history=panel("Журнал административных команд","Последние 10 попыток из Mini App. Принято ≠ запущено; статус не гарантирует доставку Telegram.");
      table(history,["Время","Админ","Владелец","Действие","Итог"],d.history.map(r=>[new Date(r.at*1000).toLocaleString("ru-RU"),r.actor,r.owner_id,r.action,r.result]));
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Каталог ботов",()=>load("admin_bots",adminBotListParams)));}
  }
  async function previewAdminBots(ids,action,cardId=null){
    const seq=++serial;view.replaceChildren();setNotice("Подготавливаем подтверждение…");topOfPage();
    const back=()=>cardId?openAdminBot(cardId):load("admin_bots",adminBotListParams);setBack(back);
    try{
      const d=await adminRuntime({op:"preview",bot_ids:ids,action});if(seq!==serial)return;
      setNotice("");const p=panel(`${d.title} · ${d.items.length} бот(а)`,d.effect);p.classList.add("confirmation");
      table(p,["Бот","Владелец","Статус"],d.items.map(b=>[`${b.username} · #${b.id}`,b.owner_id,b.status]));
      p.append(el("p",`Подтверждение действует ${d.ttl} сек.`,"muted"));let busy=false;
      const confirm=button("Подтвердить",async()=>{
        if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;setNotice("Выполняем команды…");
        try{const result=await adminRuntime({op:"confirm",nonce:d.nonce});if(seq!==serial)return;
          view.replaceChildren();setNotice(result.complete?"Все команды обработаны.":"Не все команды выполнены. Проверьте результаты перед повтором.",!result.complete);
          const report=panel("Результат операций","Команды не повторяются автоматически. Обработано не означает доступность Telegram.");
          const labels={processed:"Обработано",unknown:"Не подтверждено",skipped:"Не выполнено"};
          table(report,["Бот","Результат"],result.items.map(r=>[`#${r.id}`,labels[r.result]||"Неизвестно"]));report.append(button("Вернуться и обновить",back,"primary wide"));setBack(back);
        }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)p.append(button("Обновить данные",back,"wide"));}
      },action==="stop"?"danger":"primary");
      const cancel=button("Отмена",async()=>{if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;
        try{await adminRuntime({op:"cancel",nonce:d.nonce});if(seq===serial)back();}catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)p.append(button("Вернуться",back));}});
      const actions=el("div",null,"runtime-actions");actions.append(confirm,cancel);p.append(actions);setBack(()=>cancel.click());
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("Вернуться",back));}
  }
  async function openBot(id, message="", warning=false) {
    const seq=++serial;pending?.abort();active="bot_card";params={bot_id:id};navigation();topOfPage();
    view.replaceChildren();setNotice("Загрузка карточки…");$("refresh").hidden=false;
    try{
      const d=await runtime({op:"inspect",bot_id:id});if(seq!==serial)return;
      setNotice(message,warning);const p=panel(d.username==="—"?`Бот #${id}`:d.username,`${d.template} · #${id}`);
      p.append(button("← Мои боты",()=>load("bots",botListParams)));
      kv(p,"Статус в БД",d.status,d.status==="Запущен"?"good":"");
      kv(p,"Режим работы",d.desired?"Должен работать":"Остановлен");
      kv(p,"Наблюдение супервизора",d.live===null?"Нет свежих данных":d.live?"Процесс / задача запущены":"Не запущен");
      kv(p,"Тип запуска",d.shared===null?"Нет данных":d.shared?"Общий worker":"Отдельный процесс");
      if(d.uncertain)p.append(el("p","Ответ worker потерян. Веб-управление и смена владельца временно заблокированы; обратитесь к администратору.","bad"));
      const actions=el("div",null,"runtime-actions");
      for(const opt of d.options){const b=button(opt.label,()=>previewBot(id,opt.action),opt.action==="stop"?"danger":opt.action==="restart"?"":"primary");b.disabled=!opt.enabled;actions.append(b);}p.append(actions);
      metrics(["Пользователи",d.users],["Активны сегодня",d.active_today],["Хостинг",d.free_hosting?"Бесплатно":`${d.hosting_days} сут.`],["Нетто за 30 дней",d.earnings]);
      const details=panel("Хостинг и заработок","Активность — допущенные взаимодействия за московские сутки без владельца; нет данных ≠ 0.");
      kv(details,"Остаток хостинга",d.hosting);kv(details,"Тариф в сутки",d.hosting_price);kv(details,"VIP",d.vip?"Да":"Нет");kv(details,"На продаже",d.for_sale?"Да":"Нет");
      details.append(button("Отчёт по начислениям →",()=>load("earnings",{bot_id:id,period:"30"}),"wide"));
      const growth=panel("Управление ботом","Аудитория, рекламные начисления и оформление меню.");
      growth.append(button("Открыть аналитику →",()=>openAnalytics(id,"30"),"primary wide"));
      const h=panel("Последние команды Mini App","Только ваши операции по этому боту. Статус команды не гарантирует доставку сообщений Telegram.");
      for(const entry of d.history){const row=el("div",null,"history-row");row.append(el("b",entry.action),el("span",entry.result,"muted"),el("small",new Date(entry.at*1000).toLocaleString()));h.append(row);}
      if(!d.history.length)h.append(el("p","Команд пока нет.","muted"));
      foldPanel(h,"История команд");
      foldPanel(details,"Хостинг и заработок");
      const studio=growth;
      p.after(growth);
      studio.append(button("Студия оформления →",()=>openDesign(id),"primary wide"));
      const chat=panel("Другие настройки","Платежи, передача, удаление, приветствия и настройки шаблона пока доступны в Telegram.");
      if(typeof tg?.close==="function")chat.append(button("Вернуться в чат",()=>tg.close(),"wide"));
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Мои боты",()=>load("bots",botListParams)));}
  }
  // Inline SVG attributes are allowed by the existing strict CSP; no injected HTML or styles.
  function analyticsChart(parent, points, keys, labels, money=false) {
    const ns="http://www.w3.org/2000/svg";
    const svg=document.createElementNS(ns,"svg");svg.setAttribute("viewBox","0 0 320 158");
    svg.classList.add("growth-chart");svg.setAttribute("aria-hidden","true");
    function shape(tag,attrs){const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);svg.append(n);return n;}
    const values=points.flatMap(p=>keys.map(k=>p[k])).filter(Number.isFinite);
    if(!values.length){parent.append(el("p","Нет наблюдений за этот период.","muted"));return;}
    const low=Math.min(0,...values),high=Math.max(1,...values),span=high-low;
    const x=i=>12+i*296/Math.max(1,points.length-1),y=v=>12+(high-v)*122/span;
    for(let i=0;i<5;i++)shape("line",{x1:12,x2:308,y1:12+i*30.5,y2:12+i*30.5,class:"growth-grid"});
    shape("line",{x1:12,x2:308,y1:y(0),y2:y(0),class:"growth-zero"});
    const cursor=shape("line",{x1:x(points.length-1),x2:x(points.length-1),y1:8,y2:140,class:"growth-cursor"});
    keys.forEach((key,j)=>{
      let path="",started=false;
      points.forEach((p,i)=>{const v=p[key];if(!Number.isFinite(v)){started=false;return;}
        path+=`${started?"L":"M"}${x(i)} ${y(v)} `;started=true;});
      shape("path",{d:path,class:`growth-line series-${j}`});
      points.forEach((p,i)=>{if(Number.isFinite(p[key]))shape("circle",{cx:x(i),cy:y(p[key]),r:points.length>15?1.6:2.7,class:`growth-point series-${j}`});});
    });
    const legend=el("div",null,"growth-legend");labels.forEach((label,j)=>legend.append(el("span",label,`series-${j}`)));
    const scale=el("small",money?`Шкала: ${(low/100).toLocaleString("ru-RU")} — ${(high/100).toLocaleString("ru-RU")} ₽`:`Шкала: ${low} — ${high}`);
    const slider=el("input");slider.type="range";slider.min=0;slider.max=points.length-1;slider.value=points.length-1;
    slider.setAttribute("aria-label","Выбрать день на графике");slider.className="growth-slider";
    const detail=el("div",null,"growth-detail");detail.setAttribute("aria-live","polite");
    function inspect(i){const p=points[i];cursor.setAttribute("x1",x(i));cursor.setAttribute("x2",x(i));slider.value=i;
      detail.replaceChildren(el("b",p.day+(p.partial?" · неполный день":"")));
      keys.forEach((key,j)=>kv(detail,labels[j],p[key]===null?"Нет данных":money?p.net:String(p[key])));}
    slider.addEventListener("input",()=>inspect(Number(slider.value)));
    svg.addEventListener("pointerup",e=>{const r=svg.getBoundingClientRect();const n=Math.round(((e.clientX-r.left)/r.width*320-12)/296*(points.length-1));inspect(Math.max(0,Math.min(points.length-1,n)));});
    const axis=el("div",null,"growth-axis");axis.append(el("small",points[0].day.slice(5)),el("small",points.at(-1).day.slice(5)));
    parent.append(legend,scale,svg,axis,slider,detail);inspect(points.length-1);
  }
  async function openAnalytics(id,period="30") {
    const seq=++serial;pending?.abort();active="bot_analytics";params={bot_id:id,period};navigation();topOfPage();
    view.replaceChildren();setNotice("Загрузка аналитики…");$("refresh").hidden=false;
    try{
      const d=await endpoint("analytics",{bot_id:id,period});if(seq!==serial)return;
      setNotice("");const p=panel(d.username==="—"?`Бот #${id}`:d.username,"Analytics & Growth · календарные дни МСК");
      p.append(button("← Карточка бота",()=>openBot(id)));const opts=el("div",null,"pills");
      for(const k of ["7","30"])opts.append(button(`${k} дней`,()=>openAnalytics(id,k),k===period?"active":""));p.append(opts);
      const a=d.audience,f=d.finance;
      if(a.status==="ok"){
        metrics(["Сегодня",a.active["1"]],["За 7 дней",a.active["7"]],["За 30 дней",a.active["30"]],["Впервые за период",a.observed]);
        const chart=panel("Динамика аудитории","Локальные наблюдения, без владельца. История аудитории относится к боту; дни до сбора — неизвестны.");
        analyticsChart(chart,a.points,["active","registered"],["Активные","Регистрации при наблюдаемом /start"]);
        kv(chart,"Впервые наблюдались за период",a.observed);kv(chart,"Из них зарегистрировались",a.registered);
        const r=panel("Возвращения D1 / D7","Доля впервые наблюдавшихся, вернувшихся ровно через 1 или 7 дней. Когорты последних 30 дней; незакрытый день исключён.");
        for(const lag of ["1","7"]){const c=a.retention[lag];kv(r,`D${lag}`,c.eligible?`${(100*c.returned/c.eligible).toFixed(1).replace(".",",")}% · ${c.returned}/${c.eligible}`:"Нет созревших когорт");}
      }else panel("Аудитория", "Наблюдения пока недоступны. Это не означает нулевую аудиторию.");
      if(f.status==="ok"){
        metrics(["Нетто начислений",f.net]);const n=panel("Динамика начислений","Личные начисления Сети Креатора, TGrass, PiarFlow и архивных сетей за вычетом корректировок. Не банковские поступления.");
        analyticsChart(n,f.points.map((p,i)=>({...p,partial:i===f.points.length-1})),["net_kop"],["Нетто"],true);
        const networks=panel("Рекламные сети"), cards=el("div",null,"growth-networks");
        for(const n of f.networks){const card=el("article",null,"item");card.append(el("h3",n.name),el("div",n.net,"amount"));
          kv(card,"Зачтено",n.count);kv(card,"Начислено",n.credited);kv(card,"Корректировки",n.penalties);cards.append(card);}networks.append(cards);
        if(f.scenario){const c=f.scenario,h=panel("Сценарий на 30 дней",`Условный расчёт: повтор среднего за ${c.days} закрытых дней, текущий тариф хостинга. Не прогноз прибыли; прочие расходы и доходы не учтены.`);
          kv(h,"Нетто начислений",c.credits);kv(h,"Хостинг по текущему тарифу",c.hosting);kv(h,"Разница",c.difference);}
      }else panel("Начисления","Финансовые данные сейчас недоступны.");
      const m=d.monetization;
      if(m?.status==="ok"){
        const funnel=panel("Конверсия спонсоров","История относится к боту. Обязательные задания: сохранившиеся записи выдачи за период и их подтверждения к моменту отчёта. Не уникальные люди и не все исторические показы; отписки могут удалять записи.");
        for(const n of m.networks){const c=el("article",null,"item");c.append(el("h3",n.name));
          if(n.status==="ok"){kv(c,"Выдано офферов",n.issued);kv(c,"Засчитано локально",n.counted);kv(c,"Фейк / не засчитано",n.other);
            kv(c,"Конверсия",n.conversion_pct===null?"Нет данных":`${n.conversion_pct}%`);}
          else c.append(el("p","Нет доступной истории","muted"));funnel.append(c);}
        const r=m.rotation;
        if(r.status==="ok"){
          const rp=panel("Эффективность ротации","Локальные вызовы адаптеров, не отдельные HTTP-запросы. Сбор с "+new Date(r.started_at*1000).toLocaleDateString("ru-RU",{timeZone:"Europe/Moscow"})+(r.partial?"; период частичный.":"."));
          for(const n of r.networks){const c=el("article",null,"item");c.append(el("h3",n.name));kv(c,"Вызовы",n.calls);kv(c,"Выдача с офферами",`${n.with_offers} / ${n.fetch}`);kv(c,"Ошибки",n.errors);kv(c,"Пропуск по backoff",n.backoff);kv(c,"Среднее время",n.mean_ms===null?"—":`${n.mean_ms} мс`);rp.append(c);}
        }else panel("Эффективность ротации","Наблюдения пока недоступны. Сбор начинается после обновления.");
        const t=m.tasks;
        if(t.status==="ok"){
          const tp=panel("Добровольные задания","Награды во внутренних единицах бота. Не рубли, не фактические выплаты и не выручка провайдера. Резерв — на момент отчёта, вне зависимости от периода.");
          kv(tp,"Выдано за период",t.issued);kv(tp,"Из них начислено",t.converted);kv(tp,"Начислений за период",t.paid);kv(tp,"Сумма наград",t.reward);kv(tp,"Ожидают проверки",t.pending);kv(tp,"Зарезервировано",t.reserved);
        }else panel("Добровольные задания","История центра заданий пока недоступна.");
      }else panel("Монетизация","Локальная статистика заданий сейчас недоступна.");
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Карточка бота",()=>openBot(id)));}
  }
  async function previewBot(id,action){
    const seq=++serial;view.replaceChildren();setNotice("Подготавливаем подтверждение…");topOfPage();
    try{
      const d=await runtime({op:"preview",bot_id:id,action});if(seq!==serial)return;
      setNotice("");const p=panel(d.title,d.effect);p.append(el("p",`Подтверждение действует ${d.ttl} сек.`,"muted"));
      let busy=false;const actions=el("div",null,"runtime-actions");
      const confirm=button("Подтвердить",async()=>{
        if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;setNotice("Выполняем команду…");
        try{const result=await runtime({op:"confirm",nonce:d.nonce});if(seq===serial){if(result.processed)haptic("success");await openBot(id,result.processed?"Команда обработана супервизором.":"Результат не подтверждён. Проверьте состояние.",!result.processed);}}
        catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)p.append(button("Обновить карточку",()=>openBot(id),"wide"));}
      },action==="stop"?"danger":"primary");
      const cancel=button("Отмена",async()=>{
        if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;
        try{await runtime({op:"cancel",nonce:d.nonce});if(seq===serial)await openBot(id);}catch(error){editorError(error,seq);if(seq===serial)p.append(button("Обновить карточку",()=>openBot(id)));}
      });actions.append(confirm,cancel);p.append(actions);p.classList.add("confirmation");setBack(()=>cancel.click());
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Карточка",()=>openBot(id)));}
  }
  const designer = body => endpoint("design",body);
  function designPreview(parent, rows, value) {
    parent.replaceChildren();
    const phone=el("div",null,"design-phone");
    phone.append(el("small","DDDC CREATOR / TELEGRAM PREVIEW"),el("h3","Меню вашего бота"));
    let sizes=rows.map(r=>r.length);
    if(value.mode==="compact")sizes=Array(Math.ceil(value.order.length/2)).fill(2);
    if(value.mode==="focus")sizes=[1,...Array(Math.floor(value.order.length/2)).fill(2)];
    let offset=0;
    for(const size of sizes){
      const labels=value.order.slice(offset,offset+size);offset+=size;if(!labels.length)continue;
      const row=el("div",null,"design-key-row");for(const label of labels)row.append(el("span",label));phone.append(row);
    }
    if(value.enabled){const row=el("div",null,"design-key-row");row.append(el("span","📚 Разделы"));phone.append(row);}
    phone.append(el("small","Общие кнопки профиля, вывода и главной сохраняются."));parent.append(phone);
    if(value.enabled)for(const page of value.pages){if(page){const card=el("div",null,"design-page-preview");card.append(el("b",page.title),el("p",page.text));parent.append(card);}}
  }
  async function openDesign(id,message="") {
    const seq=++serial;pending?.abort();active="bot_design";params={bot_id:id};navigation();topOfPage();
    view.replaceChildren();setNotice("Загрузка оформления…");$("refresh").hidden=false;
    try{
      const data=await designer({op:"inspect",bot_id:id});if(seq!==serial)return;
      setNotice(message);renderDesign(id,data,JSON.parse(JSON.stringify(data.current)),seq);
    }catch(error){editorError(error,seq);if(seq===serial&&error.status!==401&&error.status!==403)view.append(button("← Карточка",()=>openBot(id)));}
  }
  function renderDesign(id,data,value,seq){
    setBack(()=>guardNavigation(()=>openBot(id)));
    view.replaceChildren();
    const intro=panel("Меню и разделы",`Бот #${id} · ${data.template}. Черновик хранится только до закрытия редактора. Изменения вступят в силу после публикации.`);
    intro.append(button("← Карточка бота",goBack));
    const grid=el("div",null,"design-grid"), editor=el("div",null,"design-editor"), preview=el("section",null,"panel design-preview");
    grid.append(editor,preview);view.append(grid);
    const jump=el("div",null,"pills design-jumps");jump.append(button("Редактировать ↓",()=>editor.scrollIntoView({block:"start"})),button("Предпросмотр",()=>preview.scrollIntoView({block:"start"})));intro.append(jump);
    const refresh=()=>{setDirty(JSON.stringify(value)!==JSON.stringify(data.current));designPreview(preview,data.rows,value);};
    function redraw(){renderDesign(id,data,value,seq);}
    const modes=el("section",null,"panel");modes.append(el("h2","01 · Раскладка"));
    const choices=el("div",null,"pills");for(const [key,label] of Object.entries(data.modes))choices.append(button(label,()=>{value.mode=key;redraw();},value.mode===key?"active":""));
    modes.append(choices);editor.append(modes);
    const ordering=el("section",null,"panel");ordering.append(el("h2","02 · Порядок кнопок"),el("p","Все штатные функции сохраняются. Меняется только их расположение.","muted"));
    value.order.forEach((label,i)=>{const row=el("div",null,"design-order"),name=el("span",`${i+1}. ${label}`);
      const move=delta=>{const j=i+delta;[value.order[i],value.order[j]]=[value.order[j],value.order[i]];redraw();};
      const up=button("↑",()=>move(-1)),down=button("↓",()=>move(1));up.disabled=i===0;down.disabled=i===value.order.length-1;
      up.setAttribute("aria-label",`Выше: ${label}`);down.setAttribute("aria-label",`Ниже: ${label}`);row.append(name,up,down);ordering.append(row);});
    ordering.append(button("Сбросить порядок",()=>{value.order=data.rows.flat();redraw();},"wide"));editor.append(ordering);
    const pages=el("section",null,"panel");pages.append(el("h2","03 · Текстовые разделы"),el("p","До трёх страниц: FAQ, правила, контакты или информация о проекте. Обычный текст, без HTML.","muted"));
    const toggle=button(value.enabled?"Разделы включены":"Разделы выключены",()=>{value.enabled=!value.enabled;redraw();},value.enabled?"active wide":"wide");
    toggle.disabled=!value.pages.some(Boolean);toggle.setAttribute("aria-pressed",String(value.enabled));pages.append(toggle);
    value.pages.forEach((page,i)=>{const section=el("div",null,"design-page");section.append(el("h3",`Страница ${i+1}`));
      if(!page){section.append(button("+ Добавить страницу",()=>{value.pages[i]={title:"",text:""};redraw();},"wide"));}
      else{
        const title=el("input"),body=el("textarea"),titleLabel=el("label","Название","field"),bodyLabel=el("label","Текст","field");
        title.maxLength=48;title.value=page.title;body.maxLength=1000;body.rows=5;body.value=page.text;
        title.addEventListener("input",()=>{page.title=title.value;refresh();});body.addEventListener("input",()=>{page.text=body.value;refresh();});
        titleLabel.append(title);bodyLabel.append(body);section.append(titleLabel,bodyLabel,button("Удалить из черновика",()=>{value.pages[i]=null;if(!value.pages.some(Boolean))value.enabled=false;redraw();},"danger"));
      }pages.append(section);});editor.append(pages);
    const history=el("section",null,"panel");history.append(el("h2","04 · Версии"),el("p","Восстановление создаёт новый черновик. Опубликованная версия не изменится до подтверждения.","muted"));
    if(!data.history.length)history.append(el("p","Предыдущих версий нет.","muted"));
    for(const item of data.history){const row=el("div",null,"design-order");row.append(el("span",item.at?new Date(item.at*1000).toLocaleString():"Исходное меню"),button("Восстановить",()=>{value=JSON.parse(JSON.stringify(item.design));redraw();}));history.append(row);}editor.append(history);
    const actions=el("section",null,"panel");actions.append(el("h2","Публикация"),el("p","Сервер проверит черновик и покажет итоговое меню перед сохранением.","muted"));
    const review=button("Проверить и опубликовать",async()=>{
      if(seq!==serial)return;review.disabled=true;setNotice("Проверяем черновик…");
      try{const result=await designer({op:"preview",nonce:data.nonce,value});if(seq===serial)confirmDesign(id,result,seq);}
      catch(error){editorError(error,seq);review.disabled=false;}
    },"primary wide");actions.append(button("Посмотреть черновик ↑",()=>preview.scrollIntoView({block:"start"}),"wide"),review,button("Отбросить черновик",()=>openDesign(id),"wide"));editor.append(actions);refresh();
  }
  function confirmDesign(id,result,seq){
    view.replaceChildren();setNotice("");topOfPage();const p=panel("Подтверждение публикации","Это меню будет доступно пользователям бота. Проверьте кнопки и текстовые страницы.");
    const preview=el("div");designPreview(preview,result.menu.filter(r=>!r.includes("📚 Разделы")),result.value);p.append(preview);
    p.append(el("p",`Подтверждение действует ${Math.floor(result.ttl/60)} мин. История сохранится автоматически.`,"muted"));
    let busy=false;const actions=el("div",null,"runtime-actions");
    const confirm=button("Опубликовать",async()=>{if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;setNotice("Сохраняем оформление…");
      try{const reply=await designer({op:"confirm",nonce:result.nonce});if(seq===serial&&reply.published){haptic("success");await openDesign(id,"Оформление опубликовано.");}}
      catch(error){editorError(error,seq);if(seq===serial)p.append(button("Открыть редактор заново",()=>openDesign(id),"wide"));}},"primary");
    const cancel=button("Отмена",async()=>{if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;
      try{await designer({op:"cancel",nonce:result.nonce});if(seq===serial)await openDesign(id);}
      catch(error){editorError(error,seq);if(seq===serial)p.append(button("Открыть редактор заново",()=>openDesign(id),"wide"));}});
    actions.append(confirm,cancel);p.append(actions);p.classList.add("confirmation");setBack(()=>cancel.click());
  }
  async function openEditor(kind,target) {
    if(kind==="crm")return openAdminClient(target);
    if(kind==="staff")return openStaffEditor(target);
    const seq=++serial;pending?.abort();setBack(()=>load(active,params));view.replaceChildren();setNotice("Загрузка карточки…");topOfPage();
    try {
      const data=await manage({op:"inspect",kind,target});if(seq!==serial)return;
      setNotice("");
      const p=panel(data.title,"Изменения записываются в общий журнал Telegram и веб-панели.");
      p.append(button("← Назад к списку",()=>load(active,params)));
      kv(p,kind==="tariff"?"Текущий тариф":"Сохранённое значение",data.current);
      kv(p,kind==="tariff"?"Источник":"Действующее правило",data.effective);
      const f=el("div",null,"filters"),l=el("label","Действие","field"),s=el("select");
      for(const [i,opt] of data.options.entries()){const o=el("option",opt.label);o.value=String(i);s.append(o);}
      l.append(s);f.append(l);
      let input=null,field=null;
      if(kind==="tariff") {
        field=el("label",data.hint,"field");input=el("input");input.type="text";input.inputMode="decimal";input.maxLength=24;
        input.placeholder="Новое значение";field.append(input);f.append(field);
        s.addEventListener("change",()=>{field.hidden=data.options[Number(s.value)].action!=="set";input.disabled=field.hidden;});
      }
      const submit=()=>{const option=data.options[Number(s.value)];
        previewEditor(kind,target,data.revision,{...option,value:kind==="tariff"&&option.action==="set"?input.value.trim():option.value});};
      input?.addEventListener("keydown",e=>{if(e.key==="Enter")submit();});
      f.append(button("Предпросмотр",submit,"primary"));p.append(f);
      if(kind==="alerts"){const h=panel("Журнал уведомлений");h.append(button("Открыть журнал →",()=>load("admin_security",{section:"audit",category:"operations"}),"wide"));return;}
      const h=panel("Последние изменения");table(h,["Время UTC","Администратор","Действие","Было","Стало"],data.history.map(r=>[new Date(r.at*1000).toISOString().slice(0,16).replace("T"," "),r.actor,r.action,r.old,r.new]));
    }catch(error){editorError(error,seq);}
  }
  async function previewEditor(kind,target,revision,option) {
    const seq=++serial;view.replaceChildren();setNotice("Подготавливаем подтверждение…");topOfPage();
    try {
      const d=await manage({op:"preview",kind,target,revision,action:option.action,value:option.value});if(seq!==serial)return;
      setNotice("");const p=panel(d.title,d.effect);kv(p,"Было",d.old);kv(p,"Станет",d.new);p.append(el("p",`Подтверждение действует ${d.ttl/60} мин.`,"muted"));
      let busy=false;
      const confirm=button("Подтвердить изменение",async()=>{
        if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;setNotice("Сохраняем…");
        try{await manage({op:"confirm",nonce:d.nonce});if(seq===serial){haptic("success");await openEditor(kind,target);}}
        catch(error){editorError(error,seq);if(seq===serial)p.append(button("Обновить карточку",()=>openEditor(kind,target)));}
      },"primary");
      const cancel=button("Отмена",async()=>{
        if(busy||seq!==serial)return;busy=true;confirm.disabled=true;cancel.disabled=true;
        try{await manage({op:"cancel",nonce:d.nonce});if(seq===serial)await openEditor(kind,target);}catch(error){editorError(error,seq);if(seq===serial)p.append(button("Обновить карточку",()=>openEditor(kind,target)));}
      });
      const actions=el("div",null,"pills");actions.append(confirm,cancel);p.append(actions);p.classList.add("confirmation");setBack(()=>cancel.click());
    }catch(error){editorError(error,seq);if(seq===serial)view.append(button("← Открыть карточку",()=>openEditor(kind,target)));}
  }
  function retryRead(key, options, seq) {
    const retry=button("Повторить загрузку",()=>{
      if (seq!==serial || retry.disabled) return;
      retry.disabled=true;
      load(key,options);
    },"wide");
    view.append(retry);
  }
  async function load(key, options={}) {
    if (!tg?.initData) { setNotice("Откройте веб-кабинет кнопкой в личном чате с креатором. В обычном браузере вход недоступен.",true);return; }
    const directory=key==="admin_sections";
    if(directory&&!admin)return;
    if(!directory && key!==directoryTarget){directoryTarget="";directoryQuery="";}
    const apiKey=directory?"admin_home":key;
    const seq=++serial;pending?.abort();const controller=new AbortController();pending=controller;active=key;params=options;
    // Never leave previous private data visible if a request is denied or fails.
    view.replaceChildren();setNotice("Загрузка…");$("refresh").hidden=false;navigation();topOfPage();
    try {
      const {response,result}=await requestJson("api",{view:apiKey,...options},controller,READ_TIMEOUT);if(seq!==serial)return;
      if(!response.ok){if(response.status===401||response.status===403){setDirty(false);setBack(null);admin=false;directoryTarget="";directoryQuery="";lastBalance=null;active="home";params={};nav.replaceChildren();$("mode").hidden=true;$("refresh").hidden=true;$("title").textContent="Вход в кабинет";}setNotice(result.error||"Не удалось загрузить данные.",true);if(response.status>=500 || response.status===429)retryRead(key,options,seq);return;}
      if(result.view!==apiKey||!result.data)throw Error("Unexpected response");
      admin=result.admin===true;
      if(key.startsWith("admin_")&&!admin){await load("home");return;}
      navigation();render(result.data);setNotice("");
    }catch(error){if(seq===serial&&error.name!=="AbortError"){view.replaceChildren();setNotice(navigator.onLine===false?"Нет соединения. Восстановите сеть и нажмите «Обновить».":"Не удалось загрузить данные. Попробуйте обновить или снова открыть кабинет.",true);retryRead(key,options,seq);}}
  }
  $("refresh").addEventListener("click",()=>guardNavigation(()=>active==="bot_analytics"?openAnalytics(params.bot_id,params.period):active==="bot_design"?openDesign(params.bot_id):active==="bot_card"?openBot(params.bot_id):active==="admin_bot_card"?openAdminBot(params.bot_id):active==="admin_client_card"?openAdminClient(params.client_id,params.page):load(active,params)));
  if (typeof tg?.close === "function") { $("close").hidden = false; $("close").addEventListener("click", () => guardNavigation(()=>tg.close())); }
  safe(() => tg?.ready?.());safe(() => tg?.expand?.());
  // URL is only a navigation hint. The server independently authorizes admin requests.
  load(new URLSearchParams(location.search).get("section") === "admin" ? "admin_home" : "home");
})();
