"""通过本地服务选择当前会话的权限，终端不自行推断权限等级。"""

import os
import sys


def _choose(profiles, current):
    for i, item in enumerate(profiles, 1):
        mark = "（当前）" if item["mode"] == current else ""
        print(f"{i}. {item['label']}{mark}  {item['description']}")
    if len(profiles) == 1:
        return None
    if os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty():
        import msvcrt
        index = next(i for i, p in enumerate(profiles) if p["mode"] == current)
        try:
            while True:
                print(f"\r↑↓ 选择，回车确认，Esc 取消  › {profiles[index]['label']}        ", end="", flush=True)
                key = msvcrt.getwch()
                if key in ("\x1b", "\x03"):
                    return None
                if key == "\r":
                    return profiles[index]["mode"]
                if key in ("\x00", "\xe0"):
                    index = (index + {"H": -1, "P": 1}.get(msvcrt.getwch(), 0)) % len(profiles)
                elif key in ("1", "2", "3"):
                    index = int(key) - 1
        finally:
            print()
    choice = input("输入编号，回车取消：").strip()
    if choice in {"1", "2", "3"}:
        return profiles[int(choice) - 1]["mode"]
    return None


def permissions(client, session_id, requested=""):
    params = {"session_id": session_id}
    profiles = client.request("permissions/list", {})["profiles"]
    current = client.request("permissions/get", params)["mode"]
    labels = {p["mode"]: p["label"] for p in profiles}
    try:
        mode = requested or _choose(profiles, current)
    except (EOFError, KeyboardInterrupt):
        return
    if not mode or mode == current:
        return
    if mode not in labels:
        print("可用权限：" + "、".join(labels))
        return
    result = client.request("permissions/set", {**params, "mode": mode})
    print("当前会话权限：" + labels[result["mode"]])
