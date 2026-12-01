// «Серверы»: each exit's node agent — its row cell, its form, the switch of its mode.
// SHOTS=<dir> also saves pictures of the page, of the form, and of the page with it open there (servers.png, agent.png, servers-agent.png).
const fs = require("fs");
const path = require("path");
const { sleep, ok, changes, connect, open, finish, run } = require("./lib");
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
  const cells = () => page.evaluate(() => [...document.querySelectorAll("#srvBody tr")].map(tr => tr.children[2].textContent.replace(/\s+/g, " ").trim()));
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
  ok(synced && f.pressed.join() === "Применение" && f.values["Статус"] === "Синхронизирован" && f.pending.length === 0, "after the switch the row and the form say so, nothing is left to change: " + J(f));
  const job = await page.evaluate(() => (document.querySelector("#exitJob .card-title") || {}).textContent);
  ok(job === "Смена режима агента exit1-nl — готово", "the job card names the switch: " + J(job));
  const again = (await changes()).length;
  await page.evaluate(() => [...document.querySelectorAll("#agentMode button")].find(b => b.textContent === "Применение").click());
  await sleep(500);
  ok((await changes()).length === again, "pressing the mode it has sends nothing");

  await page.click('#exitAgent button[aria-label="Закрыть"]'); await sleep(200);
  ok((await form()).hidden, "«Закрыть» closes the form");
  await finish(browser, [page]);
});
