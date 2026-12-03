// «Серверы»: each exit's node agent — its row cell, its form, the switch of its mode.
// Then an exit's role (exit or edge) from its menu, and the code of a user to the edges abroad («Пользователи», the side panel).
// SHOTS=<dir> also saves pictures of the page, of the form, and of the page with it open there (servers.png, agent.png, servers-agent.png, role.png, code-entry.png).
const fs = require("fs");
const path = require("path");
const { sleep, ok, ctl, apiLog, changes, connect, open, menu, pick, finish, run } = require("./lib");
run(async () => {
  const browser = await connect();
  const page = await open(browser, "servers");
  const J = JSON.stringify;
  const wait = (p, fn, ms) => p.waitForFunction(fn, { timeout: ms || 8000, polling: 100 }).then(() => true, () => false);
  const shots = process.env.SHOTS || "";
  const shoot = async (name, element) => {
    if (!shots) return;
    fs.mkdirSync(shots, { recursive: true });
    await (element || page).screenshot({ path: path.join(shots, name), ...(element ? {} : { fullPage: true }) });
  };
  const cells = () => page.evaluate(() => [...document.querySelectorAll("#srvBody tr")].map(tr => tr.children[3].textContent.replace(/\s+/g, " ").trim()));
  const form = () => page.evaluate(() => {
    const box = document.getElementById("exitAgent");
    return {
      hidden: box.hidden,
      title: (box.querySelector(".card-title") || {}).textContent,
      pressed: [...box.querySelectorAll("#agentMode button")].filter(b => b.getAttribute("aria-pressed") === "true").map(b => b.textContent),
      modes: [...box.querySelectorAll("#agentMode button")].map(b => b.textContent),
      disabled: [...box.querySelectorAll("#agentMode button")].some(b => b.disabled),
      labels: [...box.querySelectorAll(".kv > span, .agent-label")].map(e => e.textContent),
      values: Object.fromEntries([...box.querySelectorAll(".kv")].map(kv => [kv.children[0].textContent, kv.children[1].textContent])),
      pending: [...box.querySelectorAll("#agentPending li")].map(li => li.textContent),
      hints: box.querySelectorAll(".hint, small, p").length,
    };
  });

  await wait(page, () => /Наблюдение/.test((document.querySelector('#srvBody [data-k="a:1"]') || {}).textContent || ""));
  let c = await cells();
  ok(c.join("|") === "—|Наблюдение8e41d07c5a92 · только что|—", "the agent column: the entry has none, exit1-nl observes (the version it runs, its last report), exit2-nl was set up by hand: " + J(c));
  await shoot("servers.png");

  await page.click('#srvBody [data-k="a:1"]'); await sleep(300);
  let f = await form();
  ok(!f.hidden && f.title === "Агент · exit1-nl" && f.modes.join() === "Наблюдение,Применение" && f.pressed.join() === "Наблюдение" && !f.disabled,
    "the cell opens the agent's form: its name, the mode as a choice of two, observe pressed: " + J(f));
  ok(f.labels.join() === "Режим,Статус,Версия,Применена,Отчёт,Связь,Трафик,Нагрузка,Мониторинг,Изменения" && f.hints === 0,
    "short labels and nothing that explains: " + J([f.labels, f.hints]));
  ok(f.values["Статус"] === "Наблюдение" && f.values["Версия"] === "3f9c2a71b0de" && f.values["Применена"] === "8e41d07c5a92" && f.values["Нагрузка"] === "0,18" && f.values["Мониторинг"] === "отвечает"
    && J(f.pending) === J(["файрвол: +tcp 8443", "связь: MTU 1280 → 1420"]), "its report: status, the versions, load, the stats service and the changes it would make: " + J([f.values, f.pending]));
  await shoot("agent.png", await page.$("#exitAgent"));
  await shoot("servers-agent.png");

  const before = (await changes()).length;
  await page.evaluate(() => [...document.querySelectorAll("#agentMode button")].find(b => b.textContent === "Применение").click());
  const synced = await wait(page, () => /Синхронизирован/.test((document.querySelector('#srvBody [data-k="a:1"]') || {}).textContent || ""));
  const sent = (await changes()).slice(before);
  ok(J(sent.map(x => [x.method, x.path, x.body])) === J([["POST", "/api/exits/mode", { index: 1, mode: "apply" }]]), "«Применение» sends the exit and the mode, once: " + J(sent));
  await wait(page, () => (document.querySelector("#agentMode button[aria-pressed=true]") || {}).textContent === "Применение");
  f = await form();
  ok(synced && f.pressed.join() === "Применение" && f.values["Статус"] === "Синхронизирован" && f.pending.length === 0
    && f.labels[f.labels.length - 1] === "Применено", "after the switch the row and the form say so, «Применено» in place of «Изменения», nothing is left to change: " + J(f));
  const job = await page.evaluate(() => (document.querySelector("#exitJob .card-title") || {}).textContent);
  ok(job === "Смена режима агента exit1-nl — готово", "the job card names the switch: " + J(job));
  const again = (await changes()).length;
  await page.evaluate(() => [...document.querySelectorAll("#agentMode button")].find(b => b.textContent === "Применение").click());
  await sleep(500);
  ok((await changes()).length === again, "pressing the mode it has sends nothing");

  await page.click('#exitAgent button[aria-label="Закрыть"]'); await sleep(200);
  ok((await form()).hidden, "«Закрыть» closes the form");

  // ── the role of an exit: an exit only, or an entry abroad too ──
  await ctl({ set: { edge_host: "eu.vpn.example", edge_addresses: ["198.51.100.38"] } });
  await page.reload({ waitUntil: "networkidle0" }); await sleep(500);
  const roles = () => page.evaluate(() => [...document.querySelectorAll("#srvBody tr")].map(tr => tr.children[1].textContent.trim() + (tr.children[1].querySelector(".role-chip.edge") ? "*" : "")));
  ok((await roles()).join() === "—,Выход,Выход", "the column «Роль»: the entry has none, both exits are «Выход»: " + J(await roles()));
  const roleForm = () => page.evaluate(() => {
    const box = document.getElementById("exitRole");
    const choice = [...box.querySelectorAll("#roleChoice button")];
    const apply = box.querySelector("#roleApply");
    return {
      hidden: box.hidden,
      title: (box.querySelector(".card-title") || {}).textContent,
      roles: choice.map(b => b.textContent),
      pressed: choice.filter(b => b.getAttribute("aria-pressed") === "true").map(b => b.textContent),
      labels: [...box.querySelectorAll(".kv > span, .agent-label")].map(e => e.textContent),
      values: Object.fromEntries([...box.querySelectorAll(".kv")].map(kv => [kv.children[0].textContent, kv.children[1].textContent])),
      bad: [...box.querySelectorAll(".kv b.bad")].map(b => b.textContent),
      buttons: [...box.querySelectorAll(".row .btn")].map(b => b.textContent),
      applies: !!apply && !apply.disabled,
      hints: box.querySelectorAll(".hint, small, p").length,
    };
  });
  await page.click('#srvBody button[aria-label="Действия с выходом exit1-nl"]'); await sleep(250);
  ok((await pick(page, "Роль")), "the menu of a managed exit has «Роль»");
  await sleep(300);
  let rf = await roleForm();
  ok(!rf.hidden && rf.title === "Роль · exit1-nl" && rf.roles.join() === "Выход,Вход ЕС" && rf.pressed.join() === "Выход" && rf.buttons.join() === "Отмена,Применить" && !rf.applies,
    "«Роль» opens its form: the name, the role as a choice of two with «Выход» pressed, «Отмена» and «Применить» (nothing to apply yet): " + J(rf));
  ok(rf.labels.join() === "Роль,Имя,DNS,Порт" && rf.hints === 0 && rf.values["Имя"] === "eu.vpn.example" && rf.values["DNS"] === "указывает сюда" && rf.values["Порт"] === "58728/udp" && rf.bad.length === 0,
    "short labels and nothing that explains; the edges' name, its A record points here, the users' port: " + J(rf));
  await shoot("role.png", await page.$("#exitRole"));
  await page.evaluate(() => [...document.querySelectorAll("#roleChoice button")].find(b => b.textContent === "Вход ЕС").click()); await sleep(200);
  ok((await roleForm()).applies, "another role chosen — «Применить» can be pressed");
  const beforeRole = (await changes()).length;
  await page.click("#roleApply");
  const edged = await wait(page, () => /Вход ЕС/.test((document.querySelector('#srvBody [data-k="r:1"]') || {}).textContent || ""));
  const roleSent = (await changes()).slice(beforeRole);
  ok(J(roleSent.map(x => [x.method, x.path, x.body])) === J([["POST", "/api/exits/role", { index: 1, role: "edge" }]]), "«Применить» sends the exit and the role, once: " + J(roleSent));
  ok(edged && (await roles()).join() === "—,Вход ЕС*,Выход" && (await roleForm()).hidden, "the row says «Вход ЕС» (the abroad colours), the form is closed: " + J(await roles()));
  const roleJob = await page.evaluate(() => (document.querySelector("#exitJob .card-title") || {}).textContent);
  ok(roleJob === "Смена роли exit1-nl — готово", "the job card names the change: " + J(roleJob));
  await ctl({ set: { edge_addresses: ["203.0.113.9"] } });
  await page.reload({ waitUntil: "networkidle0" }); await sleep(500);
  await page.click('#srvBody button[aria-label="Действия с выходом exit1-nl"]'); await sleep(250); await pick(page, "Роль"); await sleep(300);
  rf = await roleForm();
  ok(rf.pressed.join() === "Вход ЕС" && rf.values["DNS"] === "не указывает" && rf.bad.join() === "не указывает", "the name points elsewhere — «не указывает», marked: " + J(rf));
  await page.evaluate(() => [...document.querySelectorAll("#exitRole .row .btn")].find(b => b.textContent === "Отмена").click()); await sleep(200);
  ok((await roleForm()).hidden, "«Отмена» closes the form");

  // ── the code of a user: to the home entry, or to the edges abroad ──
  const users = await open(browser, "users");
  const codeOf = async p => p.evaluate(() => {
    const el = document.getElementById("codePanel");
    const entry = [...el.querySelectorAll("#codeEntry button")];
    return { hidden: el.hidden, entries: entry.map(b => b.textContent), pressed: entry.filter(b => b.getAttribute("aria-pressed") === "true").map(b => b.textContent),
      label: (el.querySelector(".code-entry .agent-label") || {}).textContent, uri: (document.getElementById("codeUri") || {}).value || "", qr: !!el.querySelector("img.qr") };
  });
  if (!(await users.$('[data-k="anna_phone:code"]'))) { await users.click('#userBlocks .fold[data-k="fold:g00001"]'); await sleep(300); }
  await users.click('[data-k="anna_phone:code"]'); await sleep(600);
  let cp = await codeOf(users);
  ok(!cp.hidden && cp.label === "Вход" && cp.entries.join() === "Россия,Заграница" && cp.pressed.join() === "Россия" && /^vpn:\/\/A/.test(cp.uri) && cp.qr,
    "an edge is there: «Вход: Россия | Заграница» above the code, the home one shown: " + J(cp));
  await users.evaluate(() => [...document.querySelectorAll("#codeEntry button")].find(b => b.textContent === "Заграница").click());
  const abroad = await wait(users, () => /^vpn:\/\/E/.test((document.getElementById("codeUri") || {}).value || ""));
  cp = await codeOf(users);
  const asked = (await apiLog()).filter(x => x.method === "GET" && x.path === "/api/clients/anna_phone/qr").map(x => x.query.entry || "");
  ok(abroad && cp.pressed.join() === "Заграница" && cp.qr && asked.join() === ",eu", "«Заграница» asks for the code abroad and shows it: " + J([cp, asked]));
  await shoot("code-entry.png", await users.$("#codePanel"));
  await users.evaluate(() => [...document.querySelectorAll("#codeEntry button")].find(b => b.textContent === "Россия").click());
  ok(await wait(users, () => /^vpn:\/\/A/.test((document.getElementById("codeUri") || {}).value || "")), "«Россия» brings the home code back");
  await ctl({ set: { roles: { 1: "exit", 3: "exit" } } });
  await users.click('#codePanel button[aria-label="Закрыть"]'); await sleep(200);
  await users.click('[data-k="anna_phone:code"]'); await sleep(600);
  cp = await codeOf(users);
  ok(!cp.hidden && cp.entries.length === 0 && /^vpn:\/\/A/.test(cp.uri), "no edge — no choice of the entry, the code as before: " + J(cp));
  await users.close();
  await finish(browser, [page]);
});
