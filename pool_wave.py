"""wave@<machine>: The operator waves from the phone and this machine's own harness answers him.

A Pool hook, registered once per machine (the machine's owner chooses its engine in pool_data/wave.json):

    python3 pool_wave.py --register --engine claude|codex|hermes      (Windows: runtime\\thepool-cli.exe pool_wave.py ...)

Engines are the providers' own harnesses run on this machine, never a model API called from here:
  claude   Claude Code: `claude -p`, one conversation kept with --session-id / --resume
  codex    Codex: `codex exec`, one conversation kept with `codex exec resume <id>`
  hermes   the Hermes gateway on this machine (Inkling): one session of its own, beside the long job's
  command  any other harness: wave.json "argv", the message on stdin, the answer on stdout

What the operator writes to wave@<machine>:
  STATUS         the agents here and their state, answered at once:
                 "AGENTS claude=free codex=free inkling=busy | <a sentence>"
  SPAWN <agent>  a conversation with that agent (claude, codex, inkling = hermes, command)
  BYE            the conversation ends (and, for inkling, what the wave started is stopped); nothing else ends it:
                 a quiet conversation stays open (12-08), only SPAWN of another agent, model or effort
                 (or with "new") replaces it, since a machine holds one conversation at a time
  anything else: a message to the spawned agent (none spawned: the default one); its answer comes back
  to him as wave@<machine>.

One conversation at a time on a machine, one message at a time: a worker process takes the inbox in order and
ends when it is empty, so nothing runs while nobody waves (an Inkling wave's gateway units stop after idle_minutes
quiet and start again with the next message; its conversation stays open). BUSY (wave.json "busy": a systemd unit active, a
process running, a file present) means something here must not have an Inkling beside it, e.g. a long job:
then nothing is started. "act": true (the default) lets the harness act on this machine (Claude Code
bypassPermissions, Codex without sandbox); false keeps it to talking (Claude Code --restricted, Codex read-only).
Only senders in "allow" (default operator@phone) are answered. Nothing received is ever executed: it is only text given
to the harness, as the operator would type it.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pool  # noqa: E402

AGENT = "wave"
MAX_REPLY = 6000
DEFAULTS = {
    "engine": "claude",     # the agent a message goes to when none was spawned
    "agents": {},           # {"claude-2": {"harness": "claude", "account": "~/.claude-2", "model": "", "effort": ""}}
                            # each: harness claude|codex|hermes|command; account = its config folder (CLAUDE_CONFIG_DIR
                            # or CODEX_HOME); model and effort: else the harness's own settings. {} = one per harness found
    "engines": [],          # without "agents": the harnesses offered; [] = claude and codex on PATH, inkling if its home exists
    "paths": {},            # {"claude": "C:/.../claude.exe"} where PATH does not find one
    "allow": ["operator@phone"],
    "act": True,
    "workdir": "~",
    "command": "",          # the harness's executable, if not found on PATH
    "model": "",
    "argv": [],             # engine "command": the program and its arguments (the message goes on stdin)
    "busy": [],             # [{"unit": "long-job.target"}, {"process": "long_job.py"}, {"file": "/path"}]
    "busy_engines": ["hermes"],  # the agents the busy checks hold back (The operator: no Inkling beside a long job)
    "idle_minutes": 15,     # hermes: the units a wave started stop after this many quiet minutes (the
                            # conversation stays open until BYE: the next message starts them again)
    "timeout_minutes": 30,  # one message's turn
    "hermes": {"home": "~/.local/share/inkling-hermes", "url": "http://127.0.0.1:8642", "start_units": [],
               "health_wait": 120},
}
PREAMBLE = ("[Wave from {sender} through the Pool, typed on a phone. Your final message is sent back to him there: "
            "plain text, short. This is a conversation of its own, not any other session's work.]\n")
NOTICE = re.compile(r"^New in the Pool book from (\S+)(?: to (\S+))?:\n(.*)\n\(Read the book[^\n]*\)\s*$", re.S)


# ---- where things are kept: pool_data/wave/ ----

def home():
    return pool.DATA / "wave"


def config():
    try:
        raw = json.loads((pool.DATA / "wave.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    merged = {**DEFAULTS, **raw}
    merged["hermes"] = {**DEFAULTS["hermes"], **(raw.get("hermes") if isinstance(raw.get("hermes"), dict) else {})}
    return merged


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def state():
    return read_json(home() / "state.json")


def save_state(s):
    write_json(home() / "state.json", s)


def log(line):
    path = home() / "wave.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 500_000:
            os.replace(path, path.with_suffix(".old.log"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
    except OSError:
        pass


def reply(sender, text):
    """Back to the sender, written as wave@<this machine>."""
    if len(text) > MAX_REPLY:
        keep = home() / "answers" / f"{datetime.now():%Y%m%d-%H%M%S}.md"
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text(text, encoding="utf-8")
        text = text[:MAX_REPLY] + f"\n... (cut; the whole answer is in {keep} on {pool.NAME})"
    pool.prepare_to_write()
    results = pool.say(text, sender, AGENT)
    log(f"-> {sender}: {text[:80]!r} {pool.said_text(results)}")
    return results


# ---- what arrived ----

def parse(notice):
    """(sender, text) of a Pool notice meant for wave@<this machine>; None for anything else (the Pool wakes
    every hook for whole-pool entries and entries to the bare machine)."""
    m = NOTICE.match(notice or "")
    if not m:
        return None
    sender, to, text = m.group(1), (m.group(2) or "").lower(), m.group(3)
    if to.rpartition("@")[2] != pool.NAME or pool.agent_name(to.rpartition("@")[0].split("#")[0]) != AGENT:
        return None
    return sender.lower(), text.strip()


def busy(cfg):
    """Why this machine must not run a wave now, or ''. Units the wave started itself do not count."""
    own = set(state().get("started_units") or [])
    for check in cfg.get("busy") or []:
        if not isinstance(check, dict):
            continue
        if check.get("file") and Path(os.path.expanduser(check["file"])).exists():
            return f"{check['file']} is present"
        if check.get("unit") and check["unit"] not in own and os.name != "nt":
            r = subprocess.run(["systemctl", "--user", "is-active", check["unit"]], capture_output=True, text=True,
                               timeout=20)
            if r.stdout.strip() == "active":
                return f"{check['unit']} is running"
        if check.get("process") and check["process"] in running_commands():
            return f"{check['process']} is running"
    return ""


def running_commands():
    """Every process's command line, as one text (Linux /proc; Windows one PowerShell call)."""
    if os.name == "nt":
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"],
                           capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        return r.stdout
    found = []
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            found.append(cmdline.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace"))
        except OSError:
            pass
    return "\n".join(found)


def open_chat(s, cfg):
    """The conversation open now, or None. 12-08: it stays open until BYE, however long it is quiet."""
    return s if s.get("sender") else None


ALIASES = {"inkling": "hermes", "claude-code": "claude", "claudecode": "claude", "hermes": "hermes"}


def shown(engine):
    return "inkling" if engine == "hermes" else engine


NAMES = {"claude": "Claude", "codex": "Codex", "hermes": "Inkling", "command": "command"}


def agents(cfg):
    """{name: spec} of the agents offered here: wave.json "agents", else one per harness found (named after it)."""
    named = cfg.get("agents") if isinstance(cfg.get("agents"), dict) else {}
    if not named:
        return {h: {"harness": h} for h in harnesses(cfg)}
    out = {}
    for name, spec in named.items():
        spec = dict(spec) if isinstance(spec, dict) else {}
        h = str(spec.get("harness") or name).lower()
        spec["harness"] = ALIASES.get(h, h)
        out[str(name).lower()] = spec
    return out


def offered(cfg):
    return list(agents(cfg))


def resolve(cfg, word):
    """The agent a SPAWN word names ('' if none): its name, or a harness alias (inkling, claude-code)."""
    word = word.strip().lower()
    here = agents(cfg)
    if word in here:
        return word
    alias = ALIASES.get(word, "")
    return alias if alias in here else word


def harness_of(cfg, name):
    return (agents(cfg).get(name) or {}).get("harness", name)


def agent_cfg(cfg, name):
    """cfg as this agent runs: its own model, effort, account (config folder) and executable."""
    spec = agents(cfg).get(name) or {"harness": name}
    h = spec["harness"]
    out = {**cfg, "model": spec.get("model") or (cfg.get("model") if h == cfg["engine"] else "") or "",
           "effort": spec.get("effort") or "", "account": spec.get("account") or ""}
    if spec.get("command"):
        out["paths"] = {**(cfg.get("paths") or {}), h: spec["command"]}
    return out


def describe(cfg, name, chat=None):
    """What the phone's agent list shows: "Claude", "Codex", "Inkling"; "Claude · account claude-2" for an account
    other than the main one; while it talks, the model and effort it was spawned with: "Codex (gpt-6-luna, effort
    xhigh)". 12-07: the names, not the default models."""
    spec = agents(cfg).get(name) or {"harness": name}
    h = spec["harness"]
    text = spec.get("label") or NAMES.get(h, h)
    if chat and chat.get("engine") == name:
        text += picked(chat)
    account = agent_cfg(cfg, name)["account"]
    named = spec.get("account_name") or (Path(account).name.lstrip(".") if account else "")
    if h in ("claude", "codex") and named and named not in ("claude", "codex", "main"):
        text += f" · account {named}"
    return text


CLAUDE_MODELS = ["fable", "opus", "sonnet", "haiku"]  # Claude Code's aliases for the latest of each
CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max", "ultra"]


def codex_models(account):
    """(models, efforts) Codex lists in its own models_cache.json: the models it shows, every effort they take."""
    base = Path(os.path.expanduser(account or os.environ.get("CODEX_HOME") or "~/.codex"))
    try:
        data = json.loads((base / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    rows = data.get("models") if isinstance(data, dict) else data
    models, efforts = [], set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("visibility", "list") != "list" or not (row.get("slug") or row.get("id")):
            continue
        models.append(str(row.get("slug") or row.get("id")))
        for level in row.get("supported_reasoning_levels") or row.get("supported_reasoning_efforts") or []:
            efforts.add(str(level.get("effort") if isinstance(level, dict) else level).lower())
    efforts.discard("none")
    return models, sorted(efforts, key=lambda e: (EFFORT_ORDER.index(e) if e in EFFORT_ORDER else 99, e))


def options(cfg, name):
    """(models, efforts) the operator may pick for this agent: its "models"/"efforts" in wave.json, else the harness's own."""
    spec = agents(cfg).get(name) or {"harness": name}
    models, efforts = [str(m) for m in spec.get("models") or []], [str(e).lower() for e in spec.get("efforts") or []]
    if spec["harness"] == "claude":
        return models or CLAUDE_MODELS, efforts or CLAUDE_EFFORTS
    if spec["harness"] == "codex" and not (models and efforts):
        found_models, found_efforts = codex_models(agent_cfg(cfg, name)["account"])
        return models or found_models, efforts or found_efforts
    return models, efforts


def harnesses(cfg):
    """The harnesses found here: wave.json "engines", else claude and codex on PATH, inkling if its home exists."""
    if cfg.get("engines"):
        return [ALIASES.get(str(e).lower(), str(e).lower()) for e in cfg["engines"]]
    found = [e for e in ("claude", "codex") if (cfg.get("paths") or {}).get(e)
             or (cfg.get("command") and e == cfg["engine"]) or shutil.which(e)]
    if Path(os.path.expanduser(cfg["hermes"]["home"])).exists():
        found.append("hermes")
    if cfg["engine"] == "command" and cfg.get("argv"):
        found.append("command")
    return found


def blocked(cfg, engine, why=None):
    """Why this agent may not start now, or ''. why: busy(cfg), when already known."""
    held = cfg.get("busy_engines") or []
    if engine not in held and harness_of(cfg, engine) not in held:
        return ""
    return busy(cfg) if why is None else why


def agents_line(cfg):
    """"AGENTS claude=free codex=talking inkling=busy" and an "AGENT name: description" line for each: the phone
    reads its agent list from these lines."""
    first, _, rest = status_text(cfg).partition("\n")
    return first.split(" | ", 1)[0] + ("\n" + rest if rest else "")


def status_text(cfg):
    s = state()
    chat = open_chat(s, cfg)
    here, held = offered(cfg), busy(cfg) if cfg.get("busy") else ""
    states = []
    for engine in here:
        why = blocked(cfg, engine, held)
        if chat and chat.get("engine") == engine:
            states.append(f"{shown(engine)}=working" if worker_alive() and s.get("working") else f"{shown(engine)}=talking")
        else:
            states.append(f"{shown(engine)}={'busy' if why else 'free'}")
    reasons = {shown(e): blocked(cfg, e, held) for e in here if blocked(cfg, e, held)}
    if chat:
        now = (f"{chat['sender']} is talking with {shown(chat.get('engine', ''))}{picked(chat)} since {chat.get('since', '?')}"
               + (f", working since {s['working']}" if worker_alive() and s.get("working") else "") + ".")
    else:
        now = "Nothing spawned: SPAWN one of them, or just write (that goes to " + shown(default(cfg)) + ")."
    why = "".join(f" {name} busy: {reason}." for name, reason in reasons.items())
    acts = "they may act on this machine" if cfg["act"] else "talk only"
    described = ""
    for name in here:
        described += f"\nAGENT {shown(name)}: {describe(cfg, name, chat)}"
        models, efforts = options(cfg, name)
        if models or efforts:  # the phone's model and effort pickers
            described += f"\nOPTIONS {shown(name)}: models={','.join(models)} efforts={','.join(efforts)}"
    return f"AGENTS {' '.join(states) or 'none'} | On {pool.NAME} ({acts}). {now}{why}{described}"


def default(cfg):
    here = offered(cfg)
    engine = resolve(cfg, cfg["engine"])
    return engine if engine in here else (here[0] if here else engine)


def handle(notice, start_worker=True):
    """The hook: answer STATUS at once, queue the rest for the worker (a turn can outlast the hook's 2 minutes)."""
    got = parse(notice)
    if got is None:
        return 0
    sender, text = got
    cfg = config()
    if sender not in [a.lower() for a in cfg["allow"]]:
        log(f"refused {sender}: not in allow")
        reply(sender, f"NOT ALLOWED: wave@{pool.NAME} answers only {', '.join(cfg['allow'])}.")
        return 0
    if text.strip().upper() == "STATUS":
        reply(sender, status_text(cfg))
        return 0
    item = home() / "inbox" / f"{time.time():.6f}-{os.getpid()}.json"
    write_json(item, {"sender": sender, "text": text, "at": f"{datetime.now():%H:%M}"})
    log(f"<- {sender}: {text[:80]!r}")
    if start_worker:
        spawn_worker()
    return 0


# ---- the worker: one at a time, takes the inbox in order, ends when it is empty ----

def inbox():
    return sorted((home() / "inbox").glob("*.json"))


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def worker_alive():
    try:
        return pid_alive((home() / "worker.pid").read_text().strip())
    except OSError:
        return False


def take_lock():
    lock = home() / "worker.pid"
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            if worker_alive():
                return False
            try:
                lock.unlink()  # its worker is gone
            except OSError:
                pass
    return False


def drop_lock():
    try:
        (home() / "worker.pid").unlink()
    except OSError:
        pass


def spawn_worker():
    if worker_alive():
        return
    args = [sys.executable, "-I", str(Path(__file__).resolve()), "--work"]
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(HERE)}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED, NEW_PROCESS_GROUP, NO_WINDOW
    else:
        kw["start_new_session"] = True  # outlives the hook (the Pool gives a hook 2 minutes)
    subprocess.Popen(args, **kw)


def work(engines=None):
    """Take the inbox in order. Ends when it is empty (after idle_minutes if an inkling wave started units)."""
    engines = engines or ENGINES
    while True:
        if not take_lock():
            return 0
        try:
            while True:
                items = inbox()
                if not items:
                    if not linger(config()):
                        break
                    continue
                item = items[0]
                message = read_json(item)
                try:
                    item.unlink()
                except OSError:
                    pass
                if message:
                    one(message, engines)
        finally:
            drop_lock()
        if not inbox():  # one written while the lock was being dropped starts the loop again
            return 0


def linger(cfg):
    """Units an inkling wave started stay up for idle_minutes while nobody writes; then they stop, and the
    conversation stays open (the next message starts them again). True if a message came meanwhile."""
    s = state()
    if not s.get("started_units"):
        return False
    end = float(s.get("last") or time.time()) + 60 * float(cfg["idle_minutes"])
    while time.time() < end:
        if inbox():
            return True
        time.sleep(5)
    stop_units(state())
    return False


def not_now(cfg, engine, engines):
    """Why engine cannot have a conversation now ('' if it can)."""
    if engine not in offered(cfg) or harness_of(cfg, engine) not in engines:
        return f"no {shown(engine)} on {pool.NAME}: it offers {', '.join(map(shown, offered(cfg))) or 'nothing'}."
    why = blocked(cfg, engine)
    return f"BUSY: {shown(engine)} waits, {why}. Nothing was started on {pool.NAME}." if why else ""


def start(cfg, s, sender, engine, engines, model="", effort=""):
    """A new conversation of sender with engine; (state, '') or (None, why not)."""
    refused = not_now(cfg, engine, engines)
    if refused:
        return None, refused
    s = {"sender": sender, "since": f"{datetime.now():%H:%M}", "engine": engine, "model": model, "effort": effort,
         "session": "", "started_units": s.get("started_units") or [], "last": time.time()}
    save_state(s)
    return s, ""


def picked(s):
    """" (gpt-6-astra, effort xhigh)": the model and effort a conversation was spawned with."""
    parts = [s.get("model") or ""] + ([f"effort {s['effort']}"] if s.get("effort") else [])
    return f" ({', '.join(p for p in parts if p)})" if any(parts) else ""


def spawn(cfg, s, chat, sender, args, engines, then_message):
    """SPAWN <agent> [model=..] [effort=..] [new]: a conversation with that agent, model and effort. The open one
    goes on if it has the same three (unless "new"). True if one is open after it."""
    words = [a for a in args if "=" not in a and a.lower() != "new"]
    engine = resolve(cfg, words[0]) if words else default(cfg)
    chosen = dict(a.split("=", 1) for a in args if "=" in a)
    model, effort = chosen.get("model", "").strip(), chosen.get("effort", "").strip().lower()
    models, efforts = options(cfg, engine)
    refused = (not_now(cfg, engine, engines)
               or (f"no model {model} for {shown(engine)} on {pool.NAME}: it offers {', '.join(models) or 'none'}."
                   if model and model not in models else "")
               or (f"no effort {effort} for {shown(engine)} on {pool.NAME}: it offers {', '.join(efforts) or 'none'}."
                   if effort and effort not in efforts else ""))
    if refused:
        reply(sender, refused)
        return False  # the open conversation, if any, goes on
    fresh = any(a.lower() == "new" for a in args)
    if (chat and not fresh and chat.get("engine") == engine and (chat.get("model") or "") == model
            and (chat.get("effort") or "") == effort):
        if not then_message:
            reply(sender, f"SPAWNED already: {shown(engine)}{picked(chat)} goes on.\n" + agents_line(cfg))
        return True
    if chat:
        bye(s, cfg, quiet=True, keep_units=engine == chat.get("engine"), why="a new spawn")
    s, why = start(cfg, state(), sender, engine, engines, model, effort)
    reply(sender, why or f"SPAWNED {shown(engine)}{picked(s)} on {pool.NAME} "
          f"({'it may act on this machine' if cfg['act'] else 'talk only'}). Write here; Bye ends it.\n"
          + agents_line(cfg))
    return bool(s)


def one(message, engines):
    cfg = config()
    sender, text = message["sender"], message["text"].strip()
    s = state()
    first, _, after = text.partition("\n")  # "SPAWN codex model=x\n<message>": spawn, then the message
    words = first.split()
    head = words[0].upper() if words else ""
    if head == "BYE":
        said = bye(s, cfg) if open_chat(s, cfg) and s["sender"] == sender else "BYE: nothing was open."
        reply(sender, said + "\n" + agents_line(cfg))
        return
    chat = open_chat(s, cfg)
    if chat and chat["sender"] != sender:
        reply(sender, f"BUSY: wave@{pool.NAME} is talking with {chat['sender']}; try again later.")
        return
    if head == "SPAWN":
        if not spawn(cfg, s, chat, sender, words[1:], engines, bool(after.strip())) or not after.strip():
            return
        text, s = after.strip(), state()
        chat = open_chat(s, cfg)
    if not chat:
        s, why = start(cfg, s, sender, default(cfg), engines)
        if not s:
            reply(sender, why)
            return
    engine = s["engine"]
    why = blocked(cfg, engine)
    if why:
        reply(sender, f"BUSY: {shown(engine)} waits, {why}. Nothing was started on {pool.NAME}.")
        return
    s.update(working=message.get("at") or f"{datetime.now():%H:%M}", last=time.time())
    save_state(s)
    run_as = agent_cfg(cfg, engine)
    run_as.update({k: s[k] for k in ("model", "effort") if s.get(k)})
    try:
        answer, session = engines[harness_of(cfg, engine)](run_as, s, PREAMBLE.format(sender=sender) + text)
        s["session"] = session or s.get("session", "")
    except Exception as exc:  # noqa: BLE001 - every failure goes back to the operator as text
        answer = f"ERROR from {shown(engine)} on {pool.NAME}: {exc}"
        log(answer)
    s.pop("working", None)
    s["last"] = time.time()
    save_state(s)
    reply(sender, answer.strip() or f"({shown(engine)} gave no text)")


def stop(units):
    """systemctl --user stop, last started first; the units stopped."""
    stopped = []
    if os.name != "nt":
        for unit in reversed(units or []):
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=120)
            stopped.append(unit)
    return stopped


def stop_units(s):
    """An inkling wave quiet for idle_minutes: its units stop, its conversation stays open."""
    stopped = stop(s.get("started_units"))
    s["started_units"] = []
    save_state(s)
    log(f"quiet: stopped {', '.join(stopped) or 'nothing'}; the conversation stays open")


def bye(s, cfg, quiet=False, keep_units=False, why="bye"):
    stopped = [] if keep_units else stop(s.get("started_units"))
    save_state({"started_units": s.get("started_units")} if keep_units and s.get("started_units") else {})
    log("conversation ended" + (f" ({why})" if quiet else "") + (f"; stopped {', '.join(stopped)}" if stopped else ""))
    return "BYE: the conversation is closed" + (f"; stopped {', '.join(stopped)}" if stopped else "") + "."


# ---- engines: (config, state, prompt) -> (answer, session to keep) ----

def harness(cfg, name):
    found = ((cfg.get("paths") or {}).get(name) or (cfg.get("command") if name == cfg["engine"] else "")
             or shutil.which(name))
    if not found:
        raise RuntimeError(f"{name} is not installed here (or set \"command\" in wave.json)")
    return found


def run(argv, prompt, cfg, account_variable=""):
    """The harness with the message on stdin; account_variable (CLAUDE_CONFIG_DIR, CODEX_HOME) names the folder
    of the account it runs as, when the agent has one."""
    kw = {"input": prompt, "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
          "timeout": 60 * float(cfg["timeout_minutes"]), "cwd": os.path.expanduser(cfg["workdir"] or "~")}
    if account_variable and cfg.get("account"):
        kw["env"] = {**os.environ, account_variable: os.path.expanduser(cfg["account"])}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    r = subprocess.run(argv, **kw)
    if r.returncode and not r.stdout.strip():
        raise RuntimeError((r.stderr or f"exit {r.returncode}").strip()[-500:])
    return r.stdout


def claude_argv(cfg, session, exe="claude"):
    argv = [exe, "-p", "--output-format", "json"]
    argv += ["--resume", session] if session else []
    argv += ["--permission-mode", "bypassPermissions"] if cfg["act"] else ["--restricted"]
    argv += ["--model", cfg["model"]] if cfg.get("model") else []
    argv += ["--effort", cfg["effort"]] if cfg.get("effort") else []
    return argv


def claude(cfg, s, prompt):
    session = s.get("session") or ""
    fresh = "" if session else str(uuid.uuid4())
    argv = claude_argv(cfg, session, harness(cfg, "claude"))
    if fresh:
        argv += ["--session-id", fresh]
    out = run(argv, prompt, cfg, "CLAUDE_CONFIG_DIR")
    try:
        result = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return out, session or fresh
    text = str(result.get("result") or "")
    if result.get("is_error"):
        text = f"ERROR from Claude Code: {text or result.get('subtype')}"
    return text, str(result.get("session_id") or session or fresh)


def codex_argv(cfg, session, last_file, exe="codex"):
    argv = [exe, "exec"] + (["resume", session] if session else [])
    argv += ["--json", "--skip-git-repo-check", "-o", str(last_file)]
    argv += (["--dangerously-bypass-approvals-and-sandbox"] if cfg["act"]
             else ["-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"'])
    argv += ["-m", cfg["model"]] if cfg.get("model") else []
    argv += ["-c", f'model_reasoning_effort="{cfg["effort"]}"'] if cfg.get("effort") else []
    return argv + ["-"]  # the message on stdin


def codex(cfg, s, prompt):
    session = s.get("session") or ""
    last = home() / "codex_last.txt"
    last.parent.mkdir(parents=True, exist_ok=True)
    last.unlink(missing_ok=True)
    out = run(codex_argv(cfg, session, last, harness(cfg, "codex")), prompt, cfg, "CODEX_HOME")
    for line in out.splitlines():  # the first event names the thread
        try:
            event = json.loads(line)
        except ValueError:
            continue
        found = event.get("thread_id") or event.get("session_id") or (event.get("msg") or {}).get("session_id")
        if found:
            session = session or str(found)
            break
    text = last.read_text(encoding="utf-8", errors="replace") if last.exists() else ""
    return text, session


def hermes(cfg, s, prompt):
    import pool_hermes_notify as hn
    h = cfg["hermes"]
    if os.name != "nt":
        for unit in h.get("start_units") or []:
            r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=20)
            if r.stdout.strip() != "active":
                subprocess.run(["systemctl", "--user", "start", unit], capture_output=True, timeout=120)
                s.setdefault("started_units", []).append(unit)
                save_state(s)
    if not hn.wait_healthy(h["url"], float(h.get("health_wait") or 120)):
        raise RuntimeError(f"the Hermes gateway is not answering at {h['url']}")
    key = hn.api_key(Path(os.path.expanduser(h["home"])))
    session = s.get("session") or f"wave-{pool.agent_name(s['sender'])}-{int(time.time())}"
    _, started = hn.request(f"{h['url']}/v1/runs", key, {"input": prompt, "session_id": session})
    run_id = started.get("run_id")
    if not run_id:
        raise RuntimeError(f"the gateway started no run: {started}")
    end = time.time() + 60 * float(cfg["timeout_minutes"])
    while time.time() < end:
        time.sleep(3)
        _, now = hn.request(f"{h['url']}/v1/runs/{run_id}", key)
        if now.get("status") not in ("queued", "running", "waiting_for_approval", None):
            return str(now.get("output") or now.get("error") or ""), session
    raise RuntimeError(f"no answer after {cfg['timeout_minutes']} minutes (run {run_id})")


def command(cfg, s, prompt):
    if not cfg.get("argv"):
        raise RuntimeError('engine "command" needs "argv" in wave.json')
    return run([str(a) for a in cfg["argv"]], prompt, cfg), ""


ENGINES = {"claude": claude, "codex": codex, "hermes": hermes, "command": command}


# ---- registering ----

def register(engine):
    path = pool.DATA / "wave.json"
    if not path.exists():
        write_json(path, {**DEFAULTS, "engine": engine})
        print(f"Wrote {path}: engine {engine}; edit it for this machine (busy checks, act, workdir).")
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "--message", "{message}"]
    r = subprocess.run([sys.executable, "-I", str(HERE / "pool.py"), "notify", "set", AGENT, "--agent", AGENT,
                        "--", *command], capture_output=True, text=True)
    print(r.stdout or r.stderr, end="")
    return r.returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--message", help="the Pool's notice (the hook)")
    parser.add_argument("--work", action="store_true", help="take the inbox (started by the hook)")
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--engine", default="claude", choices=sorted(ENGINES))
    parser.add_argument("--status", action="store_true", help="print what STATUS would answer")
    args = parser.parse_args(argv)
    pool.load_config()
    if args.register:
        return register(args.engine)
    if args.status:
        print(status_text(config()))
        return 0
    if args.work:
        return work()
    if args.message is not None:
        return handle(args.message)
    parser.error("give --message, --work, --register or --status")


if __name__ == "__main__":
    raise SystemExit(main())
