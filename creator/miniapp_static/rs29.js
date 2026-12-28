(() => {
  "use strict";
  const el = id => document.getElementById(id);
  const tg = window.Telegram?.WebApp;
  const params = new URLSearchParams(location.search);
  const bot_id = Number(params.get("bot"));
  const ticket = params.get("ticket");
  const mode = params.get("mode");
  const local = mode === "local";
  const mt = mode === "mt" || local;
  let busy = false;
  const status = text => { el("status").textContent = text; };
  const clear = () => {
    for (const id of ["hash", "key", "aid"]) el(id).value = "";
    el("qr").width = 1;
    el("scan").hidden = true;
  };
  window.addEventListener("pagehide", clear);
  el("close").onclick = () => { clear(); tg?.close(); };
  if (!tg?.initData || !Number.isSafeInteger(bot_id) || bot_id < 1 ||
      !/^[a-zA-Z0-9_-]{32}$/.test(ticket || "") || !(mt || mode === "frag")) {
    status("Откройте новую ссылку через «Мои боты → Автовыплаты».");
    return;
  }
  tg.ready();
  tg.expand();
  el("title").textContent = mt ? "Ваш Telegram" : "Прямые Stars";
  el("project").textContent = "Бот №" + bot_id;
  el("intro").textContent = mt ?
    "Подарки будут отправляться от вашего имени с личного баланса Stars. Для входа понадобятся два экрана. При запросе пароля 2FA вход остановится." :
    "Покупка Stars от 50 ⭐ с вашего баланса USDT в FragAPI. Для подарков доступ к сервису не требуется.";
  el("inputs").hidden = el(mt ? "mt" : "frag").hidden = false;
  el("submit").textContent = mt ? "Получить QR-код" : "Проверить и подключить";
  if (local) {
    el("title").textContent = "Параметры приложения";
    el("intro").textContent = "Укажите API ID и API Hash своего приложения с my.telegram.org. Вход по коду завершите на своём сервере из личного терминала. В этой форме код и пароль не нужны.";
    el("submit").textContent = "Подготовить подключение";
  }
  el("consent").onchange = () => { el("submit").disabled = busy || !el("consent").checked; };
  async function post(data) {
    const response = await fetch("rs29", {
      method: "POST", cache: "no-store", credentials: "omit", redirect: "error",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({init_data: tg.initData, ticket, bot_id, ...data})
    });
    const result = await response.json();
    if (!response.ok) throw new Error("request");
    return result;
  }
  const draw = matrix => {
    const canvas = el("qr");
    canvas.width = canvas.height = matrix.length * 8;
    const c = canvas.getContext("2d");
    c.fillStyle = "white";
    c.fillRect(0, 0, canvas.width, canvas.height);
    c.fillStyle = "black";
    matrix.forEach((row, y) => row.forEach((on, x) => {
      if (on) c.fillRect(x*8, y*8, 8, 8);
    }));
    el("scan").hidden = false;
  };
  el("submit").onclick = async () => {
    if (busy || !el("consent").checked) return;
    const api_id = Number(el("aid").value.trim());
    const api_hash = el("hash").value.trim();
    const key = el("key").value.trim();
    if (mt && (!Number.isInteger(api_id) || api_id < 1 || api_id >= 2147483648 || !/^[a-f0-9]{32}$/i.test(api_hash))) {
      status("Проверьте API ID и API Hash."); return;
    }
    if (!mt && key.length < 12) { status("Проверьте ключ FragAPI."); return; }
    busy = el("inputs").hidden = true;
    clear();
    status("Устанавливаем соединение…");
    try {
      let result = await post(mt ? {action:local ? "local" : "qr", consent:true, api_id, api_hash} : {action:"stars", consent:true, key});
      if (result.matrix) {
        const expires = result.expires;
        draw(result.matrix);
        status("");
        for (let i=0; i<36 && result.waiting; i++) {
          const seconds = Math.max(0, expires - Math.floor(Date.now()/1000));
          el("count").textContent = seconds ? "Код действует ещё " + seconds + " сек." : "Проверяем подтверждение…";
          if (!seconds) el("qr").width = 1;
          await new Promise(resolve => setTimeout(resolve, 2000));
          result = await post({action:"status"});
        }
      }
      status(result.waiting ? "Откройте админку и проверьте состояние подключения." : result.message);
      if (!result.ok && !result.waiting) el("inputs").hidden = false;
    } catch {
      status("Проверьте состояние в админке. При необходимости откройте новую ссылку подключения.");
    } finally { clear(); busy = false; }
  };
})();
