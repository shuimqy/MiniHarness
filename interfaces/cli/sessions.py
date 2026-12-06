"""通过本地服务浏览工作区会话，预览历史并选择接下来使用的会话。"""

from datetime import datetime


def _visible(text):
    """保留正文换行，转义历史消息中的终端控制字符。"""
    return "".join(c if c == "\n" or c.isprintable() else ascii(c)[1:-1] for c in text)


def choose_session(client, current):
    """返回选中的会话 ID，取消时保留原会话。"""
    offsets = [0]
    try:
        while True:
            page = client.request("session/list", {"offset": offsets[-1]})
            sessions = page["sessions"]
            if not sessions:
                print("当前工作区没有已保存的会话。")
                return current
            print("工作区会话（最近活动在前）")
            for index, item in enumerate(sessions, 1):
                when = datetime.fromtimestamp(item["updated_at"]).strftime("%Y-%m-%d %H:%M")
                title = _visible(" ".join((item["title"] or "").split()))
                marker = "（当前）" if item["session_id"] == current else ""
                print(f"{index:2}. {when}  {title}  {item['session_id']!r}{marker}")
            choices = ["输入编号"]
            if page["next_offset"] is not None:
                choices.append("n 下一页")
            if len(offsets) > 1:
                choices.append("p 上一页")
            choice = input("，".join([*choices, "回车取消："])).strip().lower()
            if not choice:
                return current
            if choice == "n" and page["next_offset"] is not None:
                offsets.append(page["next_offset"])
            elif choice == "p" and len(offsets) > 1:
                offsets.pop()
            elif choice in {str(i) for i in range(1, len(sessions) + 1)}:
                session = sessions[int(choice) - 1]["session_id"]
                preview = client.request("session/open", {"session_id": session})
                print(f"已打开会话 {session!r}")
                if preview["has_earlier"]:
                    print("以下为最近 20 条消息。")
                for message in preview["messages"]:
                    role = "你" if message["role"] == "user" else "助手"
                    suffix = "…（节选）" if message["truncated"] else ""
                    print(f"{role}> {_visible(message['text'])}{suffix}")
                if task := preview["latest_task"]:
                    print(f"最近任务 {task['run_id']}（{task['status']}）：{_visible(task['prompt'])}")
                return session
            else:
                print("请选择列表中的编号或翻页操作。")
    except (EOFError, KeyboardInterrupt):
        print()
        return current
