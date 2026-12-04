#!/usr/bin/env python3
"""The exits service (src/awgscale/exits) without a server to log into:
`ssh`, `ip`, `ping` and `awg` are stand-ins that write down what they were asked
and answer as a healthy (or, on request, a broken) new server would."""
import asyncio
import base64
import gzip
import http.server
import io
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="exits-test-")
BIN, DIR, SECRET, REMOTE = (os.path.join(T, d) for d in ("bin", "awg", "secret", "remote"))
for d in (BIN, DIR, SECRET, os.path.join(REMOTE, "stats")):
    os.makedirs(d)
PKG_REMOTE = os.path.join(ROOT, "src", "awgscale", "exits", "remote")
for f in os.listdir(PKG_REMOTE):
    if os.path.isfile(os.path.join(PKG_REMOTE, f)):
        shutil.copy(os.path.join(PKG_REMOTE, f), REMOTE)
for f in ("server.py", "Dockerfile"):
    shutil.copy(os.path.join(PKG_REMOTE, "stats", f), os.path.join(REMOTE, "stats"))
LOG, PLAN = os.path.join(T, "calls.jsonl"), os.path.join(T, "plan.json")
PW = "s3cret-Pa55 word"
IMAGES = os.path.join(T, "node-images")
os.makedirs(IMAGES)
EXIT_IMAGE = os.path.join(T, "exit-image")              # the fingerprint of the node image the exit has, once it was loaded
IPTABLES = "iptables v1.8.10 (nf_tables)"
with open(os.path.join(IMAGES, "awgscale-node-24.04.tar.gz"), "wb") as f:
    f.write(gzip.compress(b"print-2404"))               # the stand-in docker load keeps what it unpacks as the image's fingerprint
with open(os.path.join(IMAGES, "awgscale-node-24.04.print"), "w") as f:
    f.write("print-2404\n")
with open(os.path.join(IMAGES, "awgscale-node-24.04.iptables"), "w") as f:
    f.write(IPTABLES + "\n")


def tool(name, body):
    p = os.path.join(BIN, name)
    with open(p, "w") as f:
        f.write(body)
    os.chmod(p, 0o755)


tool("ssh", f'''#!/usr/bin/env python3
import json, os, sys
plan = json.load(open({PLAN!r})) if os.path.exists({PLAN!r}) else {{}}
argv, raw = sys.argv[1:], (sys.stdin.buffer.read() if not sys.stdin.isatty() else b"")
data = raw.decode(errors="replace")
cmd = argv[-1]
what = "?"
if "docker load" in cmd: what = "image"
elif "authorized_keys" in cmd: what = "key"
elif cmd == "echo @@OK": what = "login"
elif "base64 -d" in cmd: what = "file:" + cmd.split(" > ")[1].split(".new")[0]
elif "cat > " in cmd and "umask 077" in cmd:
    what = "secret:" + cmd.split("cat > ")[1].split(".new")[0]; open({T!r} + "/secret-sent", "w").write(data)
elif cmd.startswith("rm -f /etc/amnezia/amneziawg/awg0.key"): what = "key-gone"
elif "systemctl reboot" in cmd: what = "reboot"
elif "lsmod" in cmd: what = "after-reboot"
else:
    for f in os.listdir({REMOTE!r}):
        p = os.path.join({REMOTE!r}, f)
        if os.path.isfile(p) and open(p).read() == data: what = f + (":" + cmd.split("-- ")[1] if "-- " in cmd and cmd.split("-- ")[1] else "")
rec = {{"what": what, "argv": argv, "pw_env": os.environ.get("EXITS_PW"), "cmd": cmd}}
open({LOG!r}, "a").write(json.dumps(rec) + "\\n")
n = sum(1 for l in open({LOG!r}) if json.loads(l)["what"] == what)
if what in plan.get("fail", {{}}): print(plan["fail"][what]); sys.exit(1)
if what == "key":
    if os.environ.get("EXITS_PW") != plan.get("password"): sys.exit(255)
    print("@@OK")
elif what == "login":
    if plan.get("no_key") or (plan.get("lock_out") and any(json.loads(l)["what"] == "firewall.sh:arm" for l in open({LOG!r}))): sys.exit(255)
    print("@@OK")
elif what == "link.sh":
    print("@@PUB " + "E" * 43 + "="); print("@@PSK " + "P" * 43 + "=")
    for i in range(13): print("@@PARAM K%d = %d" % (i, i))
    print("@@OK awgc")
elif what == "update.sh": print("@@REBOOT нужна"); print("@@OK обновлено пакетов: 7")
elif what == "image":
    import gzip
    open({EXIT_IMAGE!r}, "w").write(gzip.decompress(raw).decode()); print("@@OK")
elif what == "node.sh:facts":
    print("@@RELEASE " + plan.get("release", "24.04")); print("@@IPTABLES " + plan.get("iptables", {IPTABLES!r}))
    has = os.path.exists({EXIT_IMAGE!r}) and "IMAGE=awgscale-node:ubuntu-" in cmd
    print("@@PRINT " + (open({EXIT_IMAGE!r}).read() if has else "none")); print("@@OK")
elif what == "node.sh:request":
    import base64
    print("@@CSR " + base64.b64encode(b"-----BEGIN CERTIFICATE REQUEST-----\\nCN=" + cmd.split("INDEX=")[1].split()[0].encode() + b"\\n").decode()); print("@@OK")
elif what == "after-reboot": print("1"); print("active")
elif what == "?": sys.exit(3)
else: print("@@OK fine")
''')
tool("ip", f'''#!/bin/sh
echo "ip $*" >> {T}/ip.log
# a link is "made by the links service" once its file is there; it stays until deleted
if [ "$1 $2" = "link show" ]; then
    [ -f {T}/no-links ] && exit 1
    [ -f {DIR}/$3.conf ] && touch {T}/up-$3
    [ -f {T}/up-$3 ]; exit $?
fi
[ "$1 $2" = "link del" ] && rm -f {T}/up-$3
exit 0
''')
tool("ping", "#!/bin/sh\nexit 0\n")
tool("awg", '#!/bin/sh\n[ "$1" = genkey ] && echo "' + "k" * 43 + '="\n[ "$1" = pubkey ] && { cat >/dev/null; echo "' + "U" * 43 + '="; }\nexit 0\n')
CONTROL = {"sign_fails": None, "reports": True, "signed": [], "nodes": None, "down": False}


class Control(http.server.BaseHTTPRequestHandler):
    """Control's own door as a stand-in: signs with a made-up certificate, and says each node reported just now."""

    def log_message(self, *args):
        pass

    def answer(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != "Bearer control-token":
            return self.answer(401, {"ok": False, "error": "unauthorized"})
        CONTROL["signed"].append(body)
        if CONTROL["sign_fails"]:
            return self.answer(400, {"ok": False, "error": CONTROL["sign_fails"]})
        self.answer(200, {"ok": True, "certificate": "CERT for " + str(body["index"]), "ca": "THE CA"})

    def do_GET(self):
        if CONTROL["down"]:
            return self.answer(503, {"ok": False, "error": "сервис сейчас не может выполнить запрос"})
        moment = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
        if CONTROL["nodes"] is not None:
            return self.answer(200, {"ok": True, "compiled": moment, "nodes": CONTROL["nodes"]})
        nodes = [{"index": i, "role": "exit", "version": None, "reported": moment if CONTROL["reports"] else None} for i in range(1, 10)]
        self.answer(200, {"ok": True, "compiled": moment, "nodes": nodes})


CONTROL_SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Control)
threading.Thread(target=CONTROL_SERVER.serve_forever, daemon=True).start()
with open(os.path.join(T, "control-token"), "w") as f:
    f.write("control-token\n")
os.environ.update(EXITS_CONTROL_URL=f"http://127.0.0.1:{CONTROL_SERVER.server_address[1]}", EXITS_CONTROL_TOKEN_FILE=os.path.join(T, "control-token"), EXITS_NODE_IMAGES=IMAGES)
os.environ.pop("CONTROL_PORT", None)
os.environ.update(PATH=BIN + ":" + os.environ["PATH"], EXITS_DIR=DIR, EXITS_SECRET=SECRET, EXITS_REMOTE=REMOTE, EXITS_PPA_KEY=os.path.join(REMOTE, "prepare.sh"),
                  EXITS_ENTRY_ADDR="198.51.100.7", EXITS_SSH=os.path.join(BIN, "ssh"), EXITS_AWG=os.path.join(BIN, "awg"), EXITS_STATE_FILE=os.path.join(T, "state.json"),
                  EXITS_WAIT="0", EXITS_CLIENT_CONF=os.path.join(DIR, "awg0.conf"), EXITS_TOKEN_FILE=os.path.join(T, "token"))
with open(os.environ["EXITS_TOKEN_FILE"], "w") as f:
    f.write("s3cret-token\n")
with open(os.path.join(DIR, "awg0.conf"), "w") as f:
    f.write("[Interface]\nPrivateKey = x\nI1 = <b 0xabcdef>\n")
from datetime import UTC, datetime, timedelta              # noqa: E402

import uvicorn                                              # noqa: E402  (the environment above must be set first)
from pydantic import ValidationError                        # noqa: E402

from awgscale.exits.app import app                          # noqa: E402
from awgscale.exits.factory import build_service            # noqa: E402
from awgscale.control.models import NodeReport, NodeSummary  # noqa: E402
from awgscale.exits.agents import status_of                 # noqa: E402
from awgscale.exits.models import AddRequest, AdoptRequest, AgentStatus, ModeRequest, RemoveRequest, RoleRequest, UpdateRequest  # noqa: E402
from awgscale.exits.settings import get_settings            # noqa: E402
from awgscale.service.errors import Refused                 # noqa: E402

LOOP = asyncio.new_event_loop()
ATTACHED = []
ROLES_SET = []
STATE = {"up": True, "hold": None}


async def fake_agent(args, timeout=200):
    """The agent as the service asks it. With STATE["hold"] set, attaching waits until it is let go: a job that is still running."""
    if args[0] == "exit-role-set":
        ROLES_SET.append(args[1:])
        return {"ok": not STATE.get("role_fails"), "error": "хранилище недоступно"}
    if args[0] == "exit-attach":
        if STATE["hold"] is not None:
            await STATE["hold"].wait()
        ATTACHED.append(json.loads(__import__("base64").b64decode(args[1])))
        return {"ok": not STATE.get("attach_fails"), "error": "нет"}
    return {"ok": True, "exits": [{"index": d["index"], "state": "up" if STATE["up"] else "down"} for d in ATTACHED]}


SVC = build_service(get_settings(), fake_agent)


class S:
    """The names the checks below use, on the service: the same calls its HTTP routes make, run to the end on one event loop."""

    Refused = Refused

    @staticmethod
    def call(work):
        return LOOP.run_until_complete(work)

    @staticmethod
    def op_add(d):
        return S.call(SVC.add(AddRequest(**d))).model_dump(mode="json")

    @staticmethod
    def op_update(d):
        return S.call(SVC.update(UpdateRequest(**d))).model_dump(mode="json")

    @staticmethod
    def op_remove(d):
        return S.call(SVC.remove(RemoveRequest(**d))).model_dump(mode="json")

    @staticmethod
    def op_adopt(d):
        return S.call(SVC.adopt(AdoptRequest(**d))).model_dump(mode="json")

    @staticmethod
    def op_mode(d):
        return S.call(SVC.set_mode(ModeRequest(**d))).model_dump(mode="json")

    @staticmethod
    def op_role(d):
        return S.call(SVC.set_role(RoleRequest(**d))).model_dump(mode="json")

    @staticmethod
    def job_public():
        job = S.call(SVC.job())
        return job.wire() if job else None

    @staticmethod
    def nodes():
        return S.call(SVC.nodes()).model_dump(mode="json")["nodes"]


n = failed = 0
OUT = io.StringIO()                                 # everything the service writes to its log
logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler(OUT)], force=True)


def ok(cond, text, detail=None):
    global n, failed
    n += 1
    if cond:
        print("ok   " + text)
    else:
        failed += 1
        print("FAIL " + text + ("\n     " + str(detail)[:600] if detail is not None else ""))


def calls():
    try:
        return [json.loads(l) for l in open(LOG)]
    except OSError:
        return []


def whats():
    return [c["what"] for c in calls()]


def plan(**k):
    json.dump(k, open(PLAN, "w"))
    open(LOG, "w").close()
    open(os.path.join(T, "ip.log"), "w").close()


def run(fn, d):
    """One request and the job it starts, to its end. → (the answer or the refusal, the job)."""
    try:
        r = fn(d)
    except (S.Refused, ValidationError) as e:          # turned down by the service, or already by the model of the request
        return str(e), None
    S.call(SVC.job_finished())
    return r, S.job_public()


ADD = {"index": 2, "name": "exit3-de", "weight": 2, "address": "45.10.20.10", "password": PW}
everything = lambda: json.dumps([[c["argv"], c["cmd"]] for c in calls()]) + open(os.environ["EXITS_STATE_FILE"]).read() + OUT.getvalue() + json.dumps(S.job_public())

# 1. a new server, with its password
plan(password=PW)
r, job = run(S.op_add, ADD)
ok(r == {"ok": True, "started": True} and job["state"] == "done" and [s["state"] for s in job["steps"]] == ["done"] * 9, "новый сервер с паролем: все девять шагов пройдены", job)
w = whats()
ok(w[0] == "key" and w[1] == "login" and w.index("prepare.sh") < w.index("link.sh") < w.index("firewall.sh:arm") < w.index("firewall.sh:keep") < w.index("stats.sh")
   < w.index("node.sh:facts") < w.index("image") < w.index("node.sh:request") < w.index("node.sh:install"),
   "порядок на сервере: ключ, вход по ключу, пакеты, туннель, файрвол (включить → подтвердить), мониторинг, агент узла (образ, запрос, установка)", w)
ok([s["key"] for s in job["steps"]][-3:] == ["attach", "up", "node"] and job["steps"][-1]["title"] == "Агент узла",
   "шаг «Агент узла» — последний: вход отвечает узлу по связи, только когда выход в каскаде", job["steps"])
install = next(c for c in calls() if c["what"] == "node.sh:install")
ok("IMAGE=awgscale-node:ubuntu-24.04" in install["cmd"] and "CONTROL_URL=https://10.77.2.2:8794" in install["cmd"] and "MODE=observe" in install["cmd"]
   and "CERT_B64=" + base64.b64encode(b"CERT for 2").decode() in install["cmd"] and "CA_B64=" + base64.b64encode(b"THE CA").decode() in install["cmd"],
   "узлу переданы образ его выпуска, адрес control на входном конце его связи, режим observe, сертификат и CA", install["cmd"][:400])
ok(CONTROL["signed"] == [{"index": 2, "request": "-----BEGIN CERTIFICATE REQUEST-----\nCN=2\n"}], "control подписал запрос, сделанный на выходе, для выхода 2", CONTROL["signed"])
ok(open(EXIT_IMAGE).read() == "print-2404", "образ агента узла загружен на выход (docker load из файла входа)")
ok(w[w.index("firewall.sh:arm") + 1] == "login", "между включением файрвола и его подтверждением — новый вход по SSH", w)
ok(ATTACHED == [{"index": 2, "name": "exit3-de", "weight": 2}], "к каскаду выход подключён один раз, с именем и долей", ATTACHED)
key = calls()[0]
ok(key["pw_env"] == PW and PW not in json.dumps(key["argv"]) and all(c["pw_env"] is None for c in calls()[1:]), "пароль дошёл до одного запуска ssh — через окружение, не в аргументах; дальше его нет нигде")
ok(PW not in everything() and "password" not in json.dumps(S.job_public()), "пароля нет ни в записи операции, ни в базе, ни в журнале сервиса")
ok('from="198.51.100.7" ssh-ed25519 ' in key["cmd"], "ключ на выходе принимается только с адреса входа", key["cmd"][-200:])
conf = open(os.path.join(DIR, "awgk2.conf")).read()
ok("Table = off" in conf and "Endpoint = 45.10.20.10:47212" in conf and "Address = 10.77.2.2/32" in conf and "I1 = <b 0xabcdef>" in conf and "K12 = 12" in conf
   and "PublicKey = " + "E" * 43 in conf and stat.S_IMODE(os.stat(os.path.join(DIR, "awgk2.conf")).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.join(DIR, "awgk2.key")).st_mode) == 0o600,
   "связь на входе: Table = off, адрес и порт выхода, параметры маскировки с выхода, файлы только для root")
link = next(c for c in calls() if c["what"] == "link.sh")
ok("ENTRY_PUB=" + "U" * 43 in link["cmd"] and "PORT=47212" in link["cmd"] and "NET=10.77.2" in link["cmd"], "выходу переданы ключ входа, порт и сеть его номера", link["cmd"][:200])
fw = next(c for c in calls() if c["what"] == "firewall.sh:arm")
ok("SSH_PORT=22" in fw["cmd"] and "UDP_PORT=47212" in fw["cmd"] and "--dport 9101" in fw["cmd"] and "-s 10.77.2.2" in fw["cmd"], "файрвол: SSH, порт туннеля и мониторинг только со стороны входа", fw["cmd"][:260])
node = S.nodes()["2"]
ok(node["address"] == "45.10.20.10" and node["managed"] is True and node["port"] == 47212, "сервер записан как управляемый", node)
ok("StrictHostKeyChecking=accept-new" in key["argv"] and "StrictHostKeyChecking=yes" in " ".join(next(c for c in calls() if c["what"] == "prepare.sh")["argv"]), "ключ сервера запоминается при первом входе, дальше — строго он")

# 2. the same request again: nothing is broken, the link is not remade
plan(password=PW)
before = open(os.path.join(DIR, "awgk2.conf")).read()
r, job = run(S.op_add, ADD)
ok(job["state"] == "done" and open(os.path.join(DIR, "awgk2.conf")).read() == before and "ip link del awgk2" not in open(os.path.join(T, "ip.log")).read(), "повтор того же запроса: связь не пересоздаётся", open(os.path.join(T, "ip.log")).read())
ok("image" not in whats() and "node.sh:install" in whats(), "повтор: образ агента уже на выходе и не отправляется снова; установка повторена (она сама не пересоздаёт работающий контейнер)", whats())

# 2a. the node step, when something is not right: the job stops there (the exit is attached already); started again, it goes on
for trouble, flags, words in (
    ("control не подписал", {"sign": "запрос сертификата назван 3, а прислан для узла 6"}, "Агент узла: control ответил 400: запрос сертификата назван 3, а прислан для узла 6"),
    ("iptables выхода не тот, что в образе", {"iptables": "iptables v1.8.11 (nf_tables)"}, "iptables в образе агента узла (iptables v1.8.10 (nf_tables)) не тот, что на сервере (iptables v1.8.11 (nf_tables))"),
    ("образа для выпуска выхода нет", {"release": "26.04"}, "образа агента узла для Ubuntu 26.04 на входе нет: добавьте 26.04 в NODE_RELEASES"),
    ("узел не отчитался", {"silent": True}, "не отчитался control через туннель"),
):
    ATTACHED.clear()
    if os.path.exists(EXIT_IMAGE):
        os.remove(EXIT_IMAGE)
    CONTROL["sign_fails"] = flags.get("sign")
    CONTROL["reports"] = not flags.get("silent")
    plan(password=PW, **{key: value for key, value in flags.items() if key in ("iptables", "release")})
    r, job = run(S.op_add, dict(ADD, index=6, address="45.10.20.16", name="exit6"))
    failed_steps = [s["key"] for s in job["steps"] if s["state"] == "fail"]
    ok(job["state"] == "failed" and failed_steps == ["node"] and words in job["error"] and ATTACHED == [{"index": 6, "name": "exit6", "weight": 2}] and (("image" in whats()) == (trouble in ("control не подписал", "узел не отчитался")))
       and (("node.sh:install" in whats()) == (trouble == "узел не отчитался")), f"{trouble}: остановка на шаге агента, причина словами — {words[:60]}", [job["error"], whats()])
CONTROL["sign_fails"] = None
CONTROL["reports"] = True
ATTACHED.clear()
plan(password=PW)
r, job = run(S.op_add, dict(ADD, index=6, address="45.10.20.16", name="exit6"))
ok(job["state"] == "done" and ATTACHED == [{"index": 6, "name": "exit6", "weight": 2}], "тот же запрос после исправления проходит до конца", job)
plan(password=PW)
S.op_remove({"index": 6})
S.call(SVC.job_finished())
ATTACHED.clear()
ATTACHED.append({"index": 2, "name": "exit3-de", "weight": 2})

# 3. no password, the key is not there
ATTACHED.clear()
plan(no_key=True)
r, job = run(S.op_add, dict(ADD, index=4, address="45.10.20.11", name="exit4", password=None))
ok(job["state"] == "failed" and job["steps"][0]["state"] == "fail" and "пароль не указан" in job["error"] and whats() == ["login"] and ATTACHED == [] and not os.path.exists(os.path.join(DIR, "awgk4.conf")),
   "без пароля и без ключа: остановка на первом шаге, на сервере и на входе ничего не сделано", job)
plan(password="other")
r, job = run(S.op_add, dict(ADD, index=4, address="45.10.20.11", name="exit4"))
ok(job["state"] == "failed" and "вход по паролю не удался" in job["error"] and PW not in json.dumps(job), "неверный пароль: понятная ошибка, пароль в неё не попадает", job)

# 4. the server is not fit / a step fails: the exit is not attached; started again, it goes on
plan(password=PW, fail={"prepare.sh": "@@ERR ядро 5.15 слишком старое: нужно 6.7 или новее"})
r, job = run(S.op_add, dict(ADD, index=4, address="45.10.20.11", name="exit4"))
ok(job["state"] == "failed" and job["error"] == "Проверка и установка пакетов: ядро 5.15 слишком старое: нужно 6.7 или новее" and ATTACHED == [] and "link.sh" not in whats() and not os.path.exists(os.path.join(DIR, "awgk4.conf")),
   "сервер не подходит: причина показана словами сервера, туннель не создаётся, к каскаду не подключён", job)
plan(password=PW, lock_out=True)
r, job = run(S.op_add, dict(ADD, index=4, address="45.10.20.11", name="exit4"))
ok(job["state"] == "failed" and "не пускает по SSH" in job["error"] and "firewall.sh:keep" not in whats() and "stats.sh" not in whats() and ATTACHED == [],
   "файрвол отрезал SSH: правила не подтверждаются (сами снимутся), выход не подключён", [job["error"], whats()])
plan(password=PW)
r, job = run(S.op_add, dict(ADD, index=4, address="45.10.20.11", name="exit4"))
ok(job["state"] == "done" and ATTACHED == [{"index": 4, "name": "exit4", "weight": 2}], "тот же запрос после исправления проходит до конца", job)
open(os.path.join(T, "no-links"), "w").close()
plan(password=PW)
r, job = run(S.op_add, dict(ADD, index=5, address="45.10.20.12", name="exit5"))
ok(job["state"] == "failed" and "vpn-links" in job["error"] and len(ATTACHED) == 1, "интерфейс на входе не появился: остановка до файрвола и подключения", job)
os.unlink(os.path.join(T, "no-links"))
STATE["up"] = False
plan(password=PW)
r, job = run(S.op_add, dict(ADD, index=5, address="45.10.20.12", name="exit5"))
ok(job["state"] == "failed" and job["steps"][-2]["state"] == "fail" and job["steps"][-3]["state"] == "done" and job["steps"][-1]["state"] == "wait" and "пока не считает его рабочим" in job["error"], "подключён, но сторож не видит его рабочим: об этом сказано", job)
STATE["up"] = True

# 5. refusals
bad = [run(S.op_add, dict(ADD, index=9, address=a))[0] for a in ("10.0.0.5", "198.51.100.7", "nope", "45.10.20.10")]
ok(all(isinstance(b, str) for b in bad) and "уже записан как выход 2" in bad[3], "частный адрес, адрес самого входа, не адрес, уже подключённый сервер — отказ", bad)
ok(isinstance(run(S.op_add, dict(ADD, index=2, address="45.10.20.99"))[0], str) and isinstance(run(S.op_add, dict(ADD, name="bad name"))[0], str) and isinstance(run(S.op_add, dict(ADD, weight=0))[0], str),
   "занятый номер, имя с пробелом, нулевая доля — отказ")
plan(password=PW)
STATE["hold"] = asyncio.Event()                     # a job that stays at «Подключение к каскаду» until it is let go
ok(S.op_add(ADD) == {"ok": True, "started": True} and S.job_public()["state"] == "running" and S.call(SVC.nodes()).busy is True, "операция идёт: так и сказано")
ok("ещё идёт" in run(S.op_add, ADD)[0] and "ещё идёт" in run(S.op_update, {"index": 2})[0] and "ещё идёт" in run(S.op_remove, {"index": 2})[0] and os.path.exists(os.path.join(DIR, "awgk2.conf")),
   "пока идёт одна операция, вторая не начинается")
STATE["hold"].set()
STATE["hold"] = None
S.call(SVC.job_finished())
ok(S.job_public()["state"] == "done" and S.call(SVC.nodes()).busy is False, "операция закончилась — сервис снова свободен")

# 6. an exit made by hand is never logged into
with open(os.path.join(DIR, "awgk3.conf"), "w") as f:
    f.write("x")
ok(isinstance(run(S.op_adopt, {"index": 7, "iface": "awgk3", "address": "45.10.20.50", "managed": True})[0], str), "выход на чужом интерфейсе (номер 7, awgk3) управляемым не записывается")
ok(S.op_adopt({"index": 3, "address": "45.10.20.50", "managed": False}) == {"ok": True} and S.nodes()["3"]["managed"] is False, "существующая связь записывается как настроенная вручную")
plan()
r, _ = run(S.op_update, {"index": 3})
ok(isinstance(r, str) and "вручную" in r and calls() == [], "обновление выхода, настроенного вручную: отказ, на сервер не заходим", r)

# 7. update
plan()
r, job = run(S.op_update, {"index": 2, "reboot": False, "name": "exit3-de"})
ok(job["state"] == "done" and whats()[0] == "login" and "update.sh" in whats() and "reboot" not in whats() and [s["state"] for s in job["steps"] if s["key"] == "reboot"] == ["skip"] and job.get("reboot_needed") is True
   and "link.sh" not in whats() and "key" not in whats(), "обновление без перезагрузки: пакеты, модуль, файрвол, мониторинг; туннель не пересоздаётся; сказано, что перезагрузка нужна", [job, whats()])
ok([s["key"] for s in job["steps"]][-2:] == ["node", "applied"] and job["steps"][-1]["state"] == "skip" and whats()[-1] == "node.sh:install" and "image" not in whats(),
   "обновление кончается агентом узла: он переустановлен, образ тот же — не отправлен; агент не применяет — «Состояние» пропущено", [job["steps"], whats()])
plan()
r, job = run(S.op_update, {"index": 2, "reboot": True})
ok(job["state"] == "done" and "reboot" in whats() and whats().index("reboot") < whats().index("after-reboot") < whats().index("firewall.sh:arm") and job.get("reboot_needed") is False,
   "обновление с перезагрузкой: сервер перезагружен, проверено, что туннель поднялся сам", [job, whats()])

# 7a. the node agent's mode, each exit its own: changed by a job of its own (login, the agent), recorded once the agent runs in it
ok(S.nodes()["2"]["node_mode"] == "observe", "новый выход записан в режиме по умолчанию (EXITS_NODE_MODE): наблюдение", S.nodes()["2"])
plan()
r, job = run(S.op_mode, {"index": 2, "mode": "apply", "name": "exit3-de"})
install = next((c for c in calls() if c["what"] == "node.sh:install"), {"cmd": ""})
ok(r == {"ok": True, "started": True} and job["state"] == "done" and job["kind"] == "mode" and job["mode"] == "apply" and [s["key"] for s in job["steps"]] == ["login", "node"]
   and "MODE=apply" in install["cmd"] and not {"update.sh", "prepare.sh", "firewall.sh:arm", "stats.sh", "link.sh", "image"} & set(whats()),
   "смена режима: только вход и агент узла, он установлен заново в режиме «применение»; пакеты, файрвол, туннель не тронуты", [r, job, whats()])
ok(S.nodes()["2"]["node_mode"] == "apply", "режим записан, когда агент в нём отчитался", S.nodes()["2"])
plan()
r, job = run(S.op_mode, {"index": 2, "mode": "apply"})
ok(r == {"ok": True, "started": False} and calls() == [], "тот же режим ещё раз: операции нет, на сервер не заходим", r)


def node_said(applied, error=None):
    """control's answer about exit 2: its agent applies, has reported (later than any step started), runs `applied`."""
    later = (__import__("datetime").datetime.now(__import__("datetime").UTC) + __import__("datetime").timedelta(minutes=1)).isoformat()
    report = {"applied": applied, "mode": "apply", "error": error, "pending": [], "trial": None}
    CONTROL["nodes"] = [{"index": 2, "role": "exit", "version": "a" * 64, "reported": later, "report": report}]


node_said("a" * 64)
plan()
r, job = run(S.op_update, {"index": 2})
install = next((c for c in calls() if c["what"] == "node.sh:install"), {"cmd": ""})
ok(job["state"] == "done" and "MODE=apply" in install["cmd"], "обновление ставит агента в режиме этого выхода, а не в общем по умолчанию", install["cmd"])
ok("firewall.sh:arm" not in whats() and "firewall.sh:keep" not in whats() and "stats.sh" in whats(),
   "агент применяет: обновление не пишет файрвол по SSH, а ждёт, что агент запустил версию control; мониторинг ставится как раньше", whats())
node_said("b" * 64, error="iptables: Bad rule")
plan()
r, job = run(S.op_update, {"index": 2})
ok(job["state"] == "failed" and [s["key"] for s in job["steps"] if s["state"] == "fail"] == ["applied"] and "iptables: Bad rule" in job["error"]
   and "firewall.sh:arm" not in whats() and "node.sh:install" in whats(),
   "агент не применил состояние: не прошёл шаг «Состояние» — после установки нового агента, со словами агента; по SSH файрвол не тронут", [job, whats()])
node_said("b" * 64)
plan()
r, job = run(S.op_update, {"index": 2})
ok(job["state"] == "failed" and "ещё пробует" in job["error"], "агент на другой версии и без ошибки — тоже не прошёл, сказано, что он молчит или ещё пробует", job["error"])
CONTROL["nodes"] = None
CONTROL["reports"] = False
plan()
r, job = run(S.op_mode, {"index": 2, "mode": "observe"})
ok(job["state"] == "failed" and job["steps"][-1]["state"] == "fail" and S.nodes()["2"]["node_mode"] == "apply", "агент в новом режиме не отчитался: запись прежняя", [job, S.nodes()["2"]])
CONTROL["reports"] = True
plan()
refusals = [run(S.op_mode, {"index": 3, "mode": "apply"})[0], run(S.op_mode, {"index": 40, "mode": "apply"})[0], run(S.op_mode, {"index": 2, "mode": "fast"})[0]]
ok("вручную" in refusals[0] and refusals[1] == "такого выхода в записях нет" and "observe" in refusals[2] and calls() == [], "смена режима: выход, настроенный вручную, неизвестный, и режим не из двух — отказ", refusals)
kept = json.load(open(os.environ["EXITS_STATE_FILE"]))
kept["exitnodes"]["2"].pop("node_mode")
json.dump(kept, open(os.environ["EXITS_STATE_FILE"], "w"))
ok("node_mode" not in S.nodes()["2"] and S.call(SVC.agents()).agents["2"].mode.value == "observe", "запись без режима (до этой версии) — наблюдение")
plan()
r, job = run(S.op_mode, {"index": 2, "mode": "observe"})
ok(r["started"] is True and job["state"] == "done" and S.nodes()["2"]["node_mode"] == "observe", "запись без режима: «наблюдение» всё же ставится заново — что запущено на выходе, запись не знает", [r, job])

# 7b. the agents as the panel sees them: the record beside control's last reports
NOW = datetime.now(UTC)
V1 = "a" * 64
V2 = "b" * 64
REPORT = {"applied": V1, "mode": "apply", "pending": [], "handshake_age_seconds": 12.5, "received_bytes": 100, "sent_bytes": 200, "load": 0.25, "stats_answers": True}
CONTROL["nodes"] = [
    {"index": 2, "role": "exit", "version": V1, "applied": V1, "reported": NOW.isoformat(), "report": REPORT},
    {"index": 3, "role": "exit", "version": V1, "applied": V1, "reported": (NOW - timedelta(minutes=10)).isoformat(), "report": dict(REPORT, mode="observe")},
    {"index": 9, "role": "exit", "version": None, "error": "нет файла связи awgk9.conf", "applied": None, "reported": None, "report": None},
]
agents = S.call(SVC.agents()).model_dump(mode="json")
two = agents["agents"]["2"]
ok(agents["control"] is None and {"2", "3", "9"} <= set(agents["agents"]) and all(agent["version"] is None for index, agent in agents["agents"].items() if index not in ("2", "3", "9")), "агенты: выходы из записей и узлы, о которых знает control", agents)
ok(two["status"] == "synced" and two["version"] == "a" * 12 and two["applied"] == "a" * 12 and two["managed"] is True and two["mode"] == "observe" and two["load"] == 0.25
   and two["handshake_age_seconds"] == 12.5 and two["received_bytes"] == 100 and two["sent_bytes"] == 200 and two["stats_answers"] is True and two["trial"] is False and two["reported"],
   "агент выхода 2: версии коротко, нагрузка, связь, трафик, мониторинг, время отчёта", two)
ok(agents["agents"]["3"]["status"] == "silent" and agents["agents"]["3"]["managed"] is False, "отчёт десятиминутной давности — «нет связи»", agents["agents"]["3"])
ok(agents["agents"]["9"]["status"] == "silent" and agents["agents"]["9"]["error"] == "нет файла связи awgk9.conf" and agents["agents"]["9"]["mode"] == "observe",
   "узел без отчёта: «нет связи», причина, по которой его состояние не собрано", agents["agents"]["9"])
WINDOW = timedelta(minutes=3)


def summary(version=V1, **report):
    return NodeSummary(index=2, role="exit", version=version, reported=NOW, report=NodeReport.model_validate(dict(REPORT, **report)))


statuses = [
    status_of(summary(error="awg syncconf: нет интерфейса"), NOW, WINDOW),
    status_of(summary(error="awg syncconf: нет интерфейса", mode="observe"), NOW, WINDOW),
    status_of(summary(mode="observe", pending=["файрвол: +tcp 443"]), NOW, WINDOW),
    status_of(summary(trial=V1), NOW, WINDOW),
    status_of(summary(version=V2), NOW, WINDOW),
    status_of(summary(), NOW, WINDOW),
    status_of(summary(), NOW + timedelta(minutes=4), WINDOW),
    status_of(None, NOW, WINDOW),
]
ok(statuses == [AgentStatus.ERROR, AgentStatus.ERROR, AgentStatus.OBSERVE, AgentStatus.APPLYING, AgentStatus.APPLYING, AgentStatus.SYNCED, AgentStatus.SILENT, AgentStatus.SILENT],
   "статус: ошибка важнее режима; наблюдение; применяется (файрвол на проверке, новая версия ещё не применена); синхронизирован; нет связи", statuses)
CONTROL["down"] = True
agents = S.call(SVC.agents()).model_dump(mode="json")
ok(agents["control"] == "control ответил 503: сервис сейчас не может выполнить запрос" and "9" not in agents["agents"] and agents["agents"]["2"]["status"] == "silent",
   "control не отвечает: одни записи и причина словами", agents)
CONTROL["down"] = False
CONTROL["nodes"] = None

# 7c. the role: an exit made an entry abroad too (an edge), and an exit only again
USERS_KEY = "uK3yOfTheUsersServer0000000000000000000000Q="
with open(os.path.join(DIR, "awg0.conf"), "w") as f:
    f.write(f"[Interface]\nPrivateKey = {USERS_KEY}\nAddress = 172.16.17.1/24\nListenPort = 51820\nI1 = <b 0xabcdef>\n")


def edge_said(role, applied=V1, error=None, reported_in=60):
    """control's answer about exit 2: compiled now for `role`, its agent applies and reported `reported_in` seconds from now."""
    reported = (datetime.now(UTC) + timedelta(seconds=reported_in)).isoformat()
    report = {"applied": applied, "mode": "apply", "error": error, "pending": [], "trial": None}
    CONTROL["nodes"] = [{"index": 2, "role": role, "version": V1, "reported": reported, "report": report}]


SVC_SETTINGS = get_settings()
plan()
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok("наблюдает" in r and calls() == [], "роль: агент только наблюдает — отказ, на сервер не заходим", r)
kept = json.load(open(os.environ["EXITS_STATE_FILE"]))
kept["exitnodes"]["2"]["node_mode"] = "apply"
json.dump(kept, open(os.environ["EXITS_STATE_FILE"], "w"))
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok("EXITS_EDGE_HOST" in r and calls() == [], "роль edge без имени для входа за границей — отказ", r)
SVC_SETTINGS.edge_host = "eu.vpn.example.net"
refusals = [run(S.op_role, {"index": 3, "role": "edge"})[0], run(S.op_role, {"index": 40, "role": "edge"})[0], run(S.op_role, {"index": 2, "role": "entry"})[0]]
ok("вручную" in refusals[0] and "в записях нет" in refusals[1] and "edge" in refusals[2] and calls() == [], "роль: выход вручную, неизвестный, роль не из двух — отказ", refusals)
edge_said("exit")
plan()
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok(job["state"] == "failed" and [st["key"] for st in job["steps"] if st["state"] == "fail"] == ["sync"] and "роль" in job["error"],
   "control ещё собирает состояние выхода, а не edge: шаг «Агент узла» не прошёл", job)
edge_said("edge", reported_in=-60)
plan()
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok(job["state"] == "failed" and job["steps"][3]["state"] == "fail", "отчёт агента старше начала шага — не считается", job)
edge_said("edge")
ROLES_SET.clear()
plan()
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok(r == {"ok": True, "started": True} and job["state"] == "done" and job["kind"] == "role" and job["role"] == "edge"
   and [(st["key"], st["state"]) for st in job["steps"]] == [("login", "done"), ("edge-key", "done"), ("role", "done"), ("sync", "done"), ("edge-key-gone", "skip")],
   "в edge: вход, ключ сервера, роль, агент узла; удаления ключа нет", job)
ok(whats() == ["login", "secret:/etc/amnezia/amneziawg/awg0.key"] and open(os.path.join(T, "secret-sent")).read() == USERS_KEY + "\n",
   "ключ сервера пользователей ушёл на выход в /etc/amnezia/amneziawg/awg0.key через stdin", whats())
secret_call = next(c for c in calls() if c["what"].startswith("secret:"))
ok("umask 077" in secret_call["cmd"] and "chmod 600" in secret_call["cmd"], "файл ключа — только для root (umask 077, 0600)", secret_call["cmd"])
ok(USERS_KEY not in everything(), "ключ сервера пользователей нигде: ни в аргументах ssh, ни в записях, ни в журнале службы, ни в операции")
ok(ROLES_SET == [["2", "edge"]] and S.nodes()["2"]["role"] == "edge", "роль записана и в настройки каскада (exit-role-set), и в запись сервера", [ROLES_SET, S.nodes()["2"]])
nodes_answer = S.call(SVC.nodes()).model_dump(mode="json")
ok(nodes_answer["edge"]["host"] == "eu.vpn.example.net" and nodes_answer["edge"]["port"] == 51820, "в ответе о серверах — имя входа за границей и порт пользователей", nodes_answer["edge"])
r, _ = run(S.op_mode, {"index": 2, "mode": "observe"})
ok("вход за границей" in r, "edge не переводится в наблюдение", r)
STATE["role_fails"] = True
edge_said("exit")
plan()
r, job = run(S.op_role, {"index": 2, "role": "exit", "name": "exit3-de"})
ok(job["state"] == "failed" and job["steps"][2]["state"] == "fail" and "настройки каскада" in job["error"] and "key-gone" not in whats(),
   "обратно в выход: настройки каскада не записаны — шаг «Роль» не прошёл, ключ на месте", job)
STATE["role_fails"] = False
ROLES_SET.clear()
plan()
r, job = run(S.op_role, {"index": 2, "role": "exit", "name": "exit3-de"})
ok(job["state"] == "done" and [(st["key"], st["state"]) for st in job["steps"]] == [("login", "done"), ("edge-key", "skip"), ("role", "done"), ("sync", "done"), ("edge-key-gone", "done")]
   and whats() == ["login", "key-gone"] and ROLES_SET == [["2", "exit"]] and S.nodes()["2"]["role"] == "exit",
   "обратно в выход: роль, агент узла применил её, и только потом ключ удалён", [job, whats()])
with open(os.path.join(DIR, "awg0.conf"), "w") as f:
    f.write("[Interface]\nAddress = 172.16.17.1/24\nI1 = <b 0xabcdef>\n")
plan()
r, job = run(S.op_role, {"index": 2, "role": "edge", "name": "exit3-de"})
ok("ключа сервера пользователей" in r and calls() == [], "без ключа сервера пользователей в awg0.conf — отказ до входа на сервер", r)
with open(os.path.join(DIR, "awg0.conf"), "w") as f:
    f.write("[Interface]\nPrivateKey = x\nI1 = <b 0xabcdef>\n")
CONTROL["nodes"] = None


async def resolved(host):
    LOOKED.append(host)
    if host == "missing.example.net":
        raise OSError("not found")
    return [__import__("ipaddress").IPv4Address("45.10.20.10"), __import__("ipaddress").IPv4Address("45.10.20.10")]


from awgscale.exits.edge import EdgeLookup                  # noqa: E402

LOOKED = []
lookup = EdgeLookup(SVC_SETTINGS, resolved)
first = S.call(lookup.name(51820))
again = S.call(lookup.name(51820))
ok([str(a) for a in first.addresses] == ["45.10.20.10"] and again == first and LOOKED == ["eu.vpn.example.net"], "имя входа за границей: A-записи без повторов; второй раз — из памяти", [first, LOOKED])
SVC_SETTINGS.edge_host = "missing.example.net"
lookup = EdgeLookup(SVC_SETTINGS, resolved)
ok(S.call(lookup.name(None)).addresses is None, "имя не разрешается — адресов нет (на панели «не указывает»)")
SVC_SETTINGS.edge_host = ""
ok(S.call(EdgeLookup(SVC_SETTINGS, resolved).name(51820)) .model_dump() == {"host": "", "addresses": None, "port": 51820}, "имени нет — ничего не спрашивается")
SVC_SETTINGS.edge_host = "eu.vpn.example.net"
SVC_SETTINGS.users_name = "vpn.example.net"
named = S.call(EdgeLookup(SVC_SETTINGS, resolved).name(51820)).model_dump()
SVC_SETTINGS.edge_host = ""
SVC_SETTINGS.users_name = ""
ok(named["name"] == "vpn.example.net" and named["host"] == "eu.vpn.example.net", "DNS по географии: рядом с именем краёв — общее имя пользователей", named)
SVC_SETTINGS.edge_host = ""

# 8. remove
plan()
r, job = run(S.op_remove, {"index": 2, "name": "exit3-de"})
ok(r == {"ok": True, "cleaning": True} and not os.path.exists(os.path.join(DIR, "awgk2.conf")) and not os.path.exists(os.path.join(DIR, "awgk2.key")) and "2" not in S.nodes()
   and "ip link del awgk2" in open(os.path.join(T, "ip.log")).read() and "clean.sh" in whats() and job["state"] == "done", "удаление: файл связи и ключ убраны, интерфейс снят, запись удалена, сервер прибран", [r, job])
plan()
with open(os.path.join(DIR, "awgk6.conf"), "w") as f:
    f.write("x")
r, job = run(S.op_remove, {"index": 3, "iface": "awgk6"})
ok(not os.path.exists(os.path.join(DIR, "awgk6.conf")) and os.path.exists(os.path.join(DIR, "awgk3.conf")), "удаление называет интерфейс само (старый выход 3 на другом интерфейсе): убирается именно его файл")
S.op_adopt({"index": 3, "address": "45.10.20.50", "managed": False})
r, job = run(S.op_remove, {"index": 3})
ok(r == {"ok": True, "cleaning": False} and calls() == [] and "3" not in S.nodes() and not os.path.exists(os.path.join(DIR, "awgk3.conf")), "удаление выхода, настроенного вручную: только сторона входа, на сервер не заходим", r)

# 9. moments are dates with a zone; what an older record kept as Unix seconds is read as the moment it was
with open(os.path.join(DIR, "awgk3.conf"), "w") as f:
    f.write("x")
S.op_adopt({"index": 3, "address": "45.10.20.50", "managed": False})
state_file = os.environ["EXITS_STATE_FILE"]
kept = json.load(open(state_file))
ok(all(isinstance(kept["exitjob"][k], str) and kept["exitjob"][k].endswith("Z") for k in ("started", "finished")), "время в записи операции — дата со временем и поясом (ISO 8601)", kept["exitjob"])
kept["exitjob"].update(started=1700000000, finished=1700000100)
kept["exitnodes"]["3"].update(added=1700000000, updated=1700000200)
json.dump(kept, open(state_file, "w"))
fresh = build_service(get_settings(), fake_agent)       # a process that has just started: it knows only what was kept
job, node = S.call(fresh.job()).wire(), S.call(fresh.nodes()).nodes["3"].wire()
ok(job["started"] == "2023-11-14T22:13:20Z" and job["finished"] == "2023-11-14T22:15:00Z" and node["added"] == "2023-11-14T22:13:20Z" and node["updated"] == "2023-11-14T22:16:40Z",
   "записи прежнего вида (время числом) читаются как те же моменты", [job, node])
kept["exitjob"].update(state="running", finished=None)
json.dump(kept, open(state_file, "w"))
S.call(fresh.mark_interrupted())
job = json.load(open(state_file))["exitjob"]
ok(job["state"] == "failed" and "прервана перезапуском" in job["error"] and job["finished"], "операция, оборванная перезапуском сервиса, так и помечается", job)

# 10. over HTTP: the real application (its own service and event loop), asked the way the agent asks
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False, log_config=None))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)
BASE = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"


def ask(method, path, body=None, token="s3cret-token"):
    req = urllib.request.Request(BASE + path, method=method, data=None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


for t in (None, "wrong", ""):
    ok(ask("GET", "/v1/nodes", token=t) == (401, {"ok": False, "error": "unauthorized"}), f"без верного токена — 401 ({t!r})")
code, r = ask("GET", "/v1/nodes")
ok(code == 200 and r["ok"] and set(r) == {"ok", "nodes", "job", "busy", "key", "edge"} and r["edge"] == {"host": "", "addresses": None, "port": None} and r["nodes"]["3"]["managed"] is False and r["busy"] is False and r["key"].startswith('from="198.51.100.7" ssh-ed25519 '),
   "список: серверы, последняя операция, занятость, строка ключа, имя входа за границей (не задано)", r)
code, r = ask("GET", "/v1/agents")
ok(code == 200 and r["ok"] is True and r["control"] is None and r["agents"]["3"]["managed"] is False, "агенты выходов через HTTP", r)
ok(ask("POST", "/v1/mode", {"index": 3, "mode": "apply"}) == (400, {"ok": False, "error": "этот выход настроен вручную — агента узла на нём нет"}) and ask("POST", "/v1/mode", {"index": 3, "mode": "x"})[0] == 422,
   "смена режима через HTTP: отказ словами, режим не из двух — 422")
code, r = ask("POST", "/v1/add", dict(ADD, index=9, address="10.0.0.5"))
ok((code, r) == (400, {"ok": False, "error": "адрес сервера: нужен внешний адрес другого сервера"}), "отказ сервиса — 400 со словами для админа", r)
ok(ask("POST", "/v1/update", {"index": 3}) == (400, {"ok": False, "error": "этот выход настроен вручную — сервис на него не заходит. Обновите его сами или подключите заново через панель"})
   and ask("POST", "/v1/update", {"index": 40})[1]["error"] == "такого выхода в записях нет" and ask("POST", "/v1/adopt", {"index": 8, "address": "45.10.20.60"})[1]["error"] == "файла этой связи на сервере нет",
   "обновление выхода, настроенного вручную, неизвестного выхода и запись несуществующей связи — 400")
code, r = ask("POST", "/v1/add", dict(ADD, name="bad name"))
ok(code == 422 and "имя выхода: латиница, цифры, точка, дефис, до 32 знаков" in json.dumps(r, ensure_ascii=False), "запрос не по форме — 422, как отвечает FastAPI, и сказано, каким должно быть поле", r)
texts = [json.dumps(ask("POST", "/v1/add", body)[1], ensure_ascii=False) for body in
         (dict(ADD, index=0), dict(ADD, weight=100), dict(ADD, address="nope"), dict(ADD, password="a\nb"))]
ok("номер выхода: от 1 до 50" in texts[0] and "доля от 1 до 99 процентов" in texts[1] and "нужен IPv4-адрес" in texts[2] and "пароль: одна строка до 200 знаков" in texts[3], "у каждого поля свои слова", texts)
no_index = {k: v for k, v in ADD.items() if k != "index"}
answers = [ask("POST", "/v1/add", body) for body in (no_index, dict(ADD, name="bad name"), dict(ADD, index="2"), b'{"password": "' + PW.encode() + b'", "index": ')]
ok(all(code == 422 for code, _ in answers) and PW not in json.dumps(answers, ensure_ascii=False), "в ответе на негодный запрос пароль не повторяется", answers)
ok(ask("POST", "/v1/add", {})[0] == 422 and ask("POST", "/v1/remove", {})[0] == 422 and ask("GET", "/v1/nothing")[0] == 404 and ask("PUT", "/v1/add")[0] == 405, "пустой запрос — 422, неизвестный путь — 404, чужой метод — 405")
ok(ask("GET", "/v1/nothing", token="wrong") == (401, {"ok": False, "error": "unauthorized"}), "токен спрашивается раньше, чем разбирается путь")
ok(all(ask("GET", path)[0] == 404 for path in ("/docs", "/redoc", "/openapi.json")), "описания API наружу нет")
plan()
code, r = ask("POST", "/v1/remove", {"index": 3})
ok((code, r) == (200, {"ok": True, "cleaning": False}) and "3" not in ask("GET", "/v1/nodes")[1]["nodes"] and calls() == [], "удаление через HTTP: тот же ответ, на сервер не заходим", r)
token_file = os.environ["EXITS_TOKEN_FILE"]
os.rename(token_file, token_file + ".away")
ok(ask("GET", "/v1/nodes") == (503, {"ok": False, "error": "no token"}), "файла с токеном нет — 503, никого не пускаем")
os.rename(token_file + ".away", token_file)
server.should_exit = True

ok(PW not in everything(), "за весь прогон пароль не появился ни в одном выводе и ни в одной записи")

# 11. node.sh itself, on a pretend exit: /etc and /var moved into a directory, docker and iptables stand-ins, the real openssl
import subprocess  # noqa: E402

X = os.path.join(T, "exit")
XBIN = os.path.join(T, "exit-bin")
for d in (os.path.join(X, "etc"), os.path.join(X, "var", "lib"), XBIN):
    os.makedirs(d, exist_ok=True)
with open(os.path.join(X, "etc", "os-release"), "w") as f:
    f.write('ID=ubuntu\nVERSION_ID="24.04"\n')
for name, body in (
    ("iptables", f'#!/bin/sh\ncat {X}/host-iptables\n'),
    ("docker", f'''#!/bin/bash
echo "docker $*" >> {X}/docker.log
case "$1 $2" in
  "image inspect") [ -e {X}/loaded ] || exit 1; case "$*" in *Id*) echo sha256:image ;; *) echo '["layer"] ["PATH=x"]' ;; esac ;;
  "inspect -f") [ -e {X}/container ] || exit 1; case "$*" in *Labels*) cat {X}/container ;; *) echo true ;; esac ;;
  "rm -f") rm -f {X}/container ;;
  "run --rm") echo "iptables v1.8.10 (nf_tables)" ;;
  "run -d") label=$(printf '%s\\n' "$@" | sed -n 's/^awgscale.node=//p'); echo "$label true" > {X}/container ;;
esac
exit 0
'''),
):
    with open(os.path.join(XBIN, name), "w") as f:
        f.write(body)
    os.chmod(os.path.join(XBIN, name), 0o755)
with open(os.path.join(X, "host-iptables"), "w") as f:
    f.write(IPTABLES + "\n")
open(os.path.join(X, "loaded"), "w").close()
script = open(os.path.join(PKG_REMOTE, "node.sh")).read().replace("/etc/", X + "/etc/").replace("/var/lib/", X + "/var/lib/").replace("sleep 2", ":")
X_ENV = {**os.environ, "PATH": XBIN + ":" + os.environ["PATH"]}


def node_sh(action, **env):
    done = subprocess.run(["bash", "-s", "--", action], input=script, env={**X_ENV, **{k: str(v) for k, v in env.items()}}, capture_output=True, text=True)
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("@@")], done.returncode


marks, code = node_sh("facts", IMAGE="awgscale-node:ubuntu-24.04")
ok(code == 0 and marks[:2] == ["RELEASE 24.04", "IPTABLES " + IPTABLES] and marks[2].startswith("PRINT ") and len(marks[2]) == len("PRINT ") + 16, "node.sh facts: выпуск, iptables, отпечаток образа", marks)
marks, code = node_sh("request", INDEX=4)
csr = base64.b64decode(marks[0][len("CSR "):]).decode() if code == 0 else ""
subject = subprocess.run(["openssl", "req", "-noout", "-verify", "-subject", "-nameopt", "RFC2253"], input=csr, capture_output=True, text=True)
key_file = os.path.join(X, "etc", "awgscale-node", "node.key")
ok(code == 0 and subject.returncode == 0 and "subject=CN=4" in subject.stdout and stat.S_IMODE(os.stat(key_file).st_mode) == 0o600, "node.sh request: ключ узла (только для root) и запрос с CN=4", (marks, subject.stdout))
key_before = open(key_file).read()
node_sh("request", INDEX=4)
ok(open(key_file).read() == key_before, "ключ узла делается один раз: повторный запрос — от того же ключа")
CA_DIR = os.path.join(T, "ca")
os.makedirs(CA_DIR)
subprocess.run(["openssl", "req", "-x509", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", os.path.join(CA_DIR, "ca.key"), "-out", os.path.join(CA_DIR, "ca.crt"),
                "-days", "2", "-subj", "/CN=test-ca"], check=True, capture_output=True)
certificate = subprocess.run(["openssl", "x509", "-req", "-CA", os.path.join(CA_DIR, "ca.crt"), "-CAkey", os.path.join(CA_DIR, "ca.key"), "-days", "2"], input=csr, capture_output=True, text=True, check=True).stdout
INSTALL = {"IMAGE": "awgscale-node:ubuntu-24.04", "CERT_B64": base64.b64encode(certificate.encode()).decode(), "CA_B64": base64.b64encode(open(os.path.join(CA_DIR, "ca.crt"), "rb").read()).decode(),
           "CONTROL_URL": "https://10.77.4.2:8794", "MODE": "observe"}
marks, code = node_sh("install", **INSTALL)
runs = [line for line in open(os.path.join(X, "docker.log")) if line.startswith("docker run -d")]
fw = os.path.join(X, "etc", "exit-firewall.conf")
ok(code == 0 and marks == ["OK агент узла запущен (observe)"] and len(runs) == 1 and os.path.isfile(fw) and open(os.path.join(X, "etc", "awgscale-node", "node.env")).read() == "NODE_CONTROL_URL=https://10.77.4.2:8794\nNODE_MODE=observe\n",
   "node.sh install: сертификат проверен, настройки записаны, exit-firewall.conf создан файлом до монтирования, контейнер запущен", (marks, runs))
ok(all(f" {flag} " in runs[0] for flag in ("--network host", "--read-only", "--cap-drop ALL", "--cap-add NET_ADMIN", f"-v {fw}:{fw}", "--restart unless-stopped", "--cap-add NET_BIND_SERVICE")),
   "контейнер: сеть хоста, корень только для чтения, только NET_ADMIN/NET_RAW/NET_BIND_SERVICE (порты 53, 80, 443 края), exit-firewall.conf смонтирован файлом", runs[0])
marks, code = node_sh("install", **INSTALL)
ok(code == 0 and "уже запущен" in marks[0] and len([line for line in open(os.path.join(X, "docker.log")) if line.startswith("docker run -d")]) == 1, "повторная установка с теми же образом и настройками контейнер не пересоздаёт", marks)
marks, code = node_sh("install", **dict(INSTALL, MODE="apply"))
ok(code == 0 and len([line for line in open(os.path.join(X, "docker.log")) if line.startswith("docker run -d")]) == 2, "другой режим — контейнер пересоздан", marks)
marks, code = node_sh("install", **dict(INSTALL, CERT_B64=base64.b64encode(open(os.path.join(CA_DIR, "ca.crt"), "rb").read()).decode()))
ok(code != 0 and "сертификат не от ключа этого узла" in marks[0] and open(os.path.join(X, "etc", "awgscale-node", "node.crt")).read() == certificate
   and not os.path.exists(os.path.join(X, "etc", "awgscale-node", "node.crt.new")), "чужой сертификат не ставится: прежний, рабочий, остаётся на месте", marks)
with open(os.path.join(X, "host-iptables"), "w") as f:
    f.write("iptables v1.8.11 (nf_tables)\n")
marks, code = node_sh("install", **INSTALL)
ok(code != 0 and marks[0].startswith("ERR iptables в образе агента узла (iptables v1.8.10 (nf_tables)) не тот, что на сервере (iptables v1.8.11 (nf_tables))"), "iptables образа не тот, что у сервера — агент не запускается", marks)
shutil.rmtree(T, ignore_errors=True)
print(f"\n{n - failed} of {n} checks passed")
sys.exit(1 if failed else 0)
