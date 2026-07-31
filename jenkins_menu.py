from __future__ import annotations

import curses
import json
import os
import sys
from typing import Any, Callable
from urllib.parse import urlparse

# 降低 Esc 键响应延迟（curses 默认等待转义序列约 1 秒）
os.environ.setdefault("ESCDELAY", "25")

STATUS_LABELS = {
    "blue": "成功",
    "red": "失败",
    "yellow": "不稳定",
    "aborted": "已中止",
    "disabled": "已禁用",
    "notbuilt": "未构建",
    "grey": "未构建",
}


def configure_colors(screen: Any) -> dict[str, int]:
    fallback = {
        "title": curses.A_BOLD,
        "normal": curses.A_NORMAL,
        "subtitle": curses.A_BOLD,
        "selected": curses.A_REVERSE | curses.A_BOLD,
        "hint": curses.A_BOLD,
        "meta": curses.A_NORMAL,
        "divider": curses.A_BOLD,
    }
    if not curses.has_colors():
        return fallback
    try:
        curses.start_color()
        if curses.COLORS >= 256:
            foreground = 16
            background = 231
            title = 27
            selected_foreground = 231
            selected_background = 27
            green = 28
        else:
            foreground = curses.COLOR_BLACK
            background = curses.COLOR_WHITE
            title = curses.COLOR_BLUE
            selected_foreground = curses.COLOR_WHITE
            selected_background = curses.COLOR_BLUE
            green = curses.COLOR_GREEN
        curses.init_pair(1, title, background)
        curses.init_pair(2, foreground, background)
        curses.init_pair(3, selected_foreground, selected_background)
        curses.init_pair(4, green, background)
        styles = {
            "title": curses.color_pair(1) | curses.A_BOLD,
            "normal": curses.color_pair(2),
            "subtitle": curses.color_pair(2) | curses.A_BOLD,
            "selected": curses.color_pair(3) | curses.A_BOLD,
            "hint": curses.color_pair(4) | curses.A_BOLD,
            "meta": curses.color_pair(4),
            "divider": curses.color_pair(1),
        }
        screen.bkgd(" ", styles["normal"])
        return styles
    except curses.error:
        return fallback


def _trim(value: str, width: int) -> str:
    if len(value) <= width:
        return value
    if width <= 1:
        return value[:width]
    return f"{value[:width - 1]}…"


def choose(
    title: str,
    items: list[Any],
    render: Callable[[Any], str],
    *,
    subtitle: str = "",
    meta: str = "",
    searchable: bool = False,
) -> Any | None:
    if not items:
        return None

    def draw(screen: Any) -> Any | None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        screen.keypad(True)
        styles = configure_colors(screen)
        selected = 0
        top = 0
        query = ""
        filtered = items
        while True:
            if searchable and query:
                lowered = query.lower()
                filtered = [
                    item
                    for item in items
                    if lowered in render(item).lower()
                ]
            else:
                filtered = items
            if selected >= len(filtered):
                selected = max(0, len(filtered) - 1)
            screen.erase()
            height, width = screen.getmaxyx()
            headers = [(title, styles["title"])]
            if subtitle:
                headers.append((subtitle, styles["subtitle"]))
            if meta:
                headers.append((meta, styles["meta"]))
            if searchable:
                headers.append(
                    (
                        f"搜索：{query}▌  （{len(filtered)}/{len(items)}）"
                        if query
                        else "搜索：直接输入文字过滤",
                        styles["subtitle"] if query else styles["meta"],
                    )
                )
            item_start = len(headers) + 2
            visible = max(1, height - item_start - 2)
            if selected < top:
                top = selected
            if selected >= top + visible:
                top = selected - visible + 1
            try:
                for row, (text, style) in enumerate(headers):
                    screen.addnstr(row, 0, text, max(1, width - 1), style)
                divider_width = min(max(1, width - 1), 72)
                screen.addnstr(
                    len(headers),
                    0,
                    "─" * divider_width,
                    divider_width,
                    styles["divider"],
                )
                if not filtered:
                    screen.addnstr(
                        item_start,
                        0,
                        "  （无匹配，Backspace 删除或 Esc 清空）",
                        max(1, width - 1),
                        styles["normal"],
                    )
                for row, index in enumerate(
                    range(top, min(len(filtered), top + visible)),
                    start=item_start,
                ):
                    marker = "› " if index == selected else "  "
                    label = marker + _trim(
                        render(filtered[index]),
                        max(1, width - 3),
                    )
                    style = (
                        styles["selected"]
                        if index == selected
                        else styles["normal"]
                    )
                    screen.addnstr(row, 0, label, max(1, width - 1), style)
                hint = (
                    "↑/↓ 选择  Enter 确认  输入过滤  Esc 清空/返回"
                    if searchable
                    else "↑/↓ 选择  Enter 确认  q/Esc 返回"
                )
                screen.addnstr(
                    height - 1,
                    0,
                    hint,
                    max(1, width - 1),
                    styles["hint"],
                )
            except curses.error:
                pass
            screen.refresh()
            key = screen.getch()
            if key == curses.KEY_UP or (
                not searchable and key == ord("k")
            ):
                if filtered:
                    selected = (selected - 1) % len(filtered)
            elif key == curses.KEY_DOWN or (
                not searchable and key == ord("j")
            ):
                if filtered:
                    selected = (selected + 1) % len(filtered)
            elif key == curses.KEY_PPAGE:
                selected = max(0, selected - visible)
            elif key == curses.KEY_NPAGE:
                selected = min(max(0, len(filtered) - 1), selected + visible)
            elif key in (curses.KEY_ENTER, 10, 13):
                if filtered:
                    return filtered[selected]
            elif key == 27:
                if searchable and query:
                    query = ""
                    selected = 0
                else:
                    return None
            elif not searchable and key == ord("q"):
                return None
            elif searchable and key in (
                curses.KEY_BACKSPACE,
                127,
                8,
            ):
                query = query[:-1]
                selected = 0
            elif searchable and 32 <= key <= 126:
                query += chr(key)
                selected = 0

    try:
        return curses.wrapper(draw)
    except KeyboardInterrupt:
        return None


def pause() -> None:
    try:
        input("\n按 Enter 返回菜单...")
    except (EOFError, KeyboardInterrupt):
        pass


def job_status(color: str) -> str:
    color = str(color or "")
    building = color.endswith("_anime")
    base = color.removesuffix("_anime")
    label = STATUS_LABELS.get(base, base or "-")
    return f"{label}·构建中" if building else label


def show_current(client: Any, job: str) -> None:
    summary = client.build_summary(job, "lastSuccessfulBuild")
    print(f"\n{job} 最近成功构建")
    print("=" * 72)
    print(f"构建编号：  #{summary.get('build')}")
    print(f"开始时间：  {summary.get('started_at') or '-'}")
    parameters = summary.get("parameters") or {}
    if parameters:
        print("构建参数：")
        for name, value in parameters.items():
            print(f"  {name} = {value}")
    else:
        print("构建参数：  （无）")
    revision = summary.get("revision") or {}
    if revision:
        print(
            f"git 版本：  {revision.get('ref') or '-'}"
            f"  ({str(revision.get('sha1') or '')[:12]})"
        )
    print(f"地址：      {summary.get('url') or '-'}")
    pause()


def fetch_tags(
    client: Any,
    job: str,
    list_tags: Callable[[str, float], list[str]],
) -> list[tuple[str, list[str]]]:
    repositories = client.git_urls(job)
    if not repositories:
        raise RuntimeError(
            "Job 配置中未找到 git 仓库地址，无法列出 tag"
        )
    return [
        (repo_url, list_tags(repo_url, client.timeout_seconds))
        for repo_url in repositories
    ]


def show_tags(
    client: Any,
    job: str,
    list_tags: Callable[[str, float], list[str]],
) -> None:
    print(f"\n正在读取 {job} 的仓库 tag…")
    for repo_url, tags in fetch_tags(client, job, list_tags):
        print(f"\n仓库：{repo_url}")
        print("=" * 72)
        if not tags:
            print("（没有 tag）")
            continue
        for tag in tags[-30:]:
            print(f"  {tag}")
        if len(tags) > 30:
            print(f"  …共 {len(tags)} 个，仅显示最新 30 个")
    pause()


def choose_tag_parameter(
    definitions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    candidates = [
        item
        for item in definitions
        if "tag" in str(item.get("name") or "").lower()
        or "git" in str(item.get("type") or "").lower()
    ]
    if len(candidates) == 1:
        return candidates[0]
    return choose(
        "选择接收 tag 的参数",
        definitions,
        lambda item: (
            f"{item.get('name') or '-':<24} "
            f"{item.get('type') or '-'}"
        ),
        subtitle="没找到明确的 tag 参数，请手动指定",
    )


def deploy(
    client: Any,
    job: str,
    list_tags: Callable[[str, float], list[str]],
) -> None:
    definitions = client.parameter_definitions(job)
    parameters: dict[str, str] = {}
    if definitions:
        parameter = choose_tag_parameter(definitions)
        if parameter is None:
            return
        choices = parameter.get("choices")
        if isinstance(choices, list) and choices:
            candidates = [str(item) for item in choices]
        else:
            print(f"\n正在读取 {job} 的仓库 tag…")
            candidates = []
            for _, tags in fetch_tags(client, job, list_tags):
                candidates.extend(tags)
        if not candidates:
            raise RuntimeError("没有可选的 tag")
        selected = choose(
            f"选择要发布的 tag（{parameter.get('name')}）",
            list(reversed(candidates[-100:])),
            lambda item: str(item),
            subtitle=f"Job：{job}",
            meta="列表按从新到旧排列",
            searchable=True,
        )
        if selected is None:
            return
        parameters[str(parameter.get("name"))] = str(selected)
    detail = (
        json.dumps(parameters, ensure_ascii=False)
        if parameters
        else "（无参数，其余参数使用默认值）"
    )
    print(f"\n即将触发构建：{job}")
    print(f"参数：{detail}")
    try:
        answer = input("确认发布？输入 yes 继续：")
    except (EOFError, KeyboardInterrupt):
        return
    if answer.strip().lower() not in {"y", "yes"}:
        print("已取消。")
        pause()
        return
    queue_url = client.trigger_build(job, parameters)
    build_number = client.queue_build_number(queue_url)
    if build_number:
        print(f"\n已触发：{job} #{build_number}")
        print(f"查看日志：jks log --job {job} --build {build_number} --tail 50")
    else:
        print("\n已进入队列，稍后可用「当前版本」或 jks current 查询。")
    pause()


def show_log(client: Any, job: str) -> None:
    text = client.console_text(job, "lastBuild")
    lines = text.splitlines()
    print(f"\n{job} 最近构建日志（末尾 60 行）")
    print("=" * 72)
    for line in lines[-60:]:
        print(line)
    pause()


def job_actions(
    client: Any,
    job: dict[str, Any],
    list_tags: Callable[[str, float], list[str]],
) -> None:
    name = str(job.get("name") or "")
    actions = [
        ("current", "[ VER ]  当前版本（最近成功构建的参数）"),
        ("tags", "[ TAG ]  可发布 tag 列表"),
        ("deploy", "[ DEP ]  发布（选 tag 触发构建）"),
        ("log", "[ LOG ]  最近构建日志"),
        ("back", "[  B  ]  返回 Job 列表"),
    ]
    while True:
        selected = choose(
            f"Job：{name}",
            actions,
            lambda item: item[1],
            subtitle=f"状态：{job_status(job.get('color'))}",
        )
        action = selected[0] if selected else None
        if action in (None, "back"):
            return
        try:
            if action == "current":
                show_current(client, name)
            elif action == "tags":
                show_tags(client, name, list_tags)
            elif action == "deploy":
                deploy(client, name, list_tags)
            elif action == "log":
                show_log(client, name)
        except KeyboardInterrupt:
            return
        except (OSError, RuntimeError) as exc:
            print(f"\n错误：{exc}", file=sys.stderr)
            pause()


def run_menu(
    client: Any,
    env: dict[str, str],
    *,
    list_tags: Callable[[str, float], list[str]],
) -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("交互菜单需要在真实终端中运行。", file=sys.stderr)
        return 1
    try:
        identity = client.who_am_i()
        jobs = client.jobs()
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    if not jobs:
        print("当前账号没有可见的 Job。", file=sys.stderr)
        return 1
    name = str(identity.get("name") or "用户")
    host = urlparse(client.base_url).hostname or client.base_url
    while True:
        job = choose(
            "Jenkins 控制台",
            jobs,
            lambda item: (
                f"{item.get('name') or '-':<44} "
                f"{job_status(item.get('color'))}"
            ),
            subtitle=f"欢迎，{name}",
            meta=f"{host}  ·  {len(jobs)} 个 Job",
            searchable=True,
        )
        if job is None:
            return 0
        try:
            job_actions(client, job, list_tags)
        except KeyboardInterrupt:
            return 130
