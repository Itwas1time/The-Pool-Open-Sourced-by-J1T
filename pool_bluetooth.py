"""Bluetooth devices for the Pool (Windows): the Pool window's "Bluetooth..." button.

Pick a paired device that runs the Pool app (The operator's phone) and Connect: the bridge
(clients/phone/pool_bridge.py) runs as its own windowless process under runtime/thepool-cli.exe, links to
the device whenever it is in reach, and starts again with the Pool (start_node calls autostart()).
Disconnect stops it and forgets the device. Files in pool_data: bluetooth.json (the chosen device),
phone_bridge.json (the bridge's state), phone_bridge.log, phone_bridge.stop (a stop request).
"""
import ctypes
import json
import os
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "pool_data"
CHOICE = DATA / "bluetooth.json"
STATE = DATA / "phone_bridge.json"
STOP = DATA / "phone_bridge.stop"
OPERATOR = DATA / "operator_status.json"  # Operator online/offline at the phone (the bridge refuses operator@phone while offline)
LOG = DATA / "phone_bridge.log"
BRIDGE = HERE / "clients" / "phone" / "pool_bridge.py"
RUNTIME = HERE / "runtime" / "thepool-cli.exe"


def paired():
    """[(address, name)] of the devices paired with this PC, from the Bluetooth service's registry keys."""
    import winreg
    found = []
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters\Devices")
    except OSError:
        return found
    with key:
        for i in range(256):
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            try:
                with winreg.OpenKey(key, sub) as device:
                    raw = winreg.QueryValueEx(device, "Name")[0]
                name = bytes(raw).split(b"\0")[0].decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            except OSError:
                name = "(no name)"
            if len(sub) == 12:
                found.append((":".join(sub[j:j + 2] for j in range(0, 12, 2)).upper(), name))
    return sorted(found, key=lambda d: d[1].lower())


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def alive(pid):
    """True if pid is a running thepool-cli.exe (a reused pid of another program does not count)."""
    if not pid:
        return False
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        size = ctypes.c_ulong(1024)
        name = ctypes.create_unicode_buffer(1024)
        return (k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259
                and k32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
                and name.value.lower().endswith("thepool-cli.exe"))
    finally:
        k32.CloseHandle(handle)


def state():
    s = read(STATE)
    s["running"] = alive(s.get("pid"))
    return s


def spawn(address):
    try:
        STOP.unlink()
    except FileNotFoundError:
        pass
    try:
        if LOG.stat().st_size > 1_000_000:  # the phone drifts in and out of reach: keep the log small
            os.replace(LOG, LOG.with_suffix(".old.log"))
    except OSError:
        pass
    log = open(LOG, "a", encoding="utf-8")
    subprocess.Popen([str(RUNTIME), "-u", str(BRIDGE), address, "--pool", str(HERE)], cwd=str(HERE),
                     stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    log.close()


def stop(wait=8.0):
    s = state()
    if not s["running"]:
        return True
    STOP.touch()
    end = time.time() + wait
    while time.time() < end:
        if not alive(s.get("pid")):
            return True
        time.sleep(0.25)
    return False


def connect(address, name):
    DATA.mkdir(parents=True, exist_ok=True)
    CHOICE.write_text(json.dumps({"address": address, "name": name}), encoding="utf-8")
    if state()["running"] and state().get("device") == address:
        return
    stop()
    spawn(address)


def disconnect():
    try:
        CHOICE.unlink()
    except FileNotFoundError:
        pass
    return stop()


def autostart():
    """Called when the Pool starts: bring the chosen device's bridge up if it is not running."""
    choice = read(CHOICE)
    if os.name == "nt" and choice.get("address") and BRIDGE.is_file() and not state()["running"]:
        spawn(choice["address"])


def operator_online():
    return read(OPERATOR).get("online", True) is not False


def set_operator(online, by="in the Pool window"):
    """The operator at the phone or not. Offline: messages to operator@phone are refused (the sender is told) and the phone stays quiet."""
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = OPERATOR.with_suffix(".part")
    tmp.write_text(json.dumps({"online": bool(online), "since": time.strftime("%H:%M"), "by": by}), encoding="utf-8")
    os.replace(tmp, OPERATOR)


def describe_operator():
    s = read(OPERATOR)
    if operator_online():
        return "The operator: online at the phone."
    return f"The operator: OFFLINE since {s.get('since', '?')} ({s.get('by', '')}): messages to operator@phone are refused."


def describe():
    choice, s = read(CHOICE), state()
    if not choice:
        return "No device connected."
    name = f"{choice.get('name')} ({choice.get('address')})"
    if not s["running"]:
        return f"{name}: the bridge is not running."
    if s.get("linked"):
        return f"{name}: linked as {s.get('me')} since {s.get('since', '?')}."
    return f"{name}: waiting for the device ({s.get('note') or 'not in reach or the app is closed'})."


def open_window(root, c):
    """The Bluetooth window: paired devices, Connect / Disconnect, and the link's state."""
    import tkinter as tk
    from tkinter import ttk
    win = tk.Toplevel(root)
    win.title("The Pool - Bluetooth")
    win.configure(bg=c["bg"])
    win.geometry("520x360")
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Paired devices (pair new ones in Windows Bluetooth settings)").pack(anchor="w")
    box = tk.Listbox(frame, height=8, bg=c["panel"], fg=c["fg"], selectbackground=c["gold"], relief="flat",
                     highlightthickness=0, font=("Segoe UI", 10), activestyle="none")
    box.pack(fill="both", expand=True, pady=(6, 8))
    devices = paired()
    chosen = read(CHOICE).get("address")
    for i, (address, name) in enumerate(devices):
        box.insert("end", f"{name}    {address}")
        if address == chosen:
            box.selection_set(i)
    status = ttk.Label(frame, text="", style="Muted.TLabel", wraplength=480, justify="left")
    status.pack(anchor="w", pady=(0, 8))
    buttons = ttk.Frame(frame)
    buttons.pack(anchor="w")

    def in_background(work, *args):
        threading.Thread(target=work, args=args, daemon=True).start()  # stopping a bridge takes seconds

    def do_connect():
        picked = box.curselection()
        if picked:
            in_background(connect, *devices[picked[0]])

    ttk.Button(buttons, text="Connect", command=do_connect).pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text="Disconnect", command=lambda: in_background(disconnect)).pack(side="left")
    ttk.Button(buttons, text="Operator offline", command=lambda: set_operator(False)).pack(side="right")
    ttk.Button(buttons, text="Operator online", command=lambda: set_operator(True)).pack(side="right", padx=(24, 8))

    def refresh():
        if not win.winfo_exists():
            return
        status.config(text=describe() + "\n" + describe_operator())
        win.after(1000, refresh)
    refresh()


if __name__ == "__main__":
    import sys
    word = (sys.argv[1:] or ["status"])[0]
    if word in ("online", "offline"):
        set_operator(word == "online", by="on the command line")
    print(describe())
    print(describe_operator())
