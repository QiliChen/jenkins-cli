#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import ProxyHandler, Request, build_opener
from xml.etree import ElementTree

CLI_SCHEMA_VERSION = 1


class JenkinsError(RuntimeError):
    pass


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {'"', "'"}
        ):
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def setting(env: dict[str, str], name: str, default: str = "") -> str:
    return os.getenv(name, env.get(name, default)).strip()


def config_directory() -> Path:
    configured = os.getenv("XDG_CONFIG_HOME", "").strip()
    if configured:
        return Path(configured).expanduser() / "jenkins-cli"
    return Path.home() / ".config/jenkins-cli"


def default_env_file() -> Path:
    configured = os.getenv("JENKINS_ENV_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    central = config_directory() / ".env"
    if central.is_file():
        return central
    adjacent = Path(__file__).resolve().with_name(".env")
    if adjacent.is_file():
        return adjacent
    return central


def _prompt(label: str, current: str, *, secret: bool = False) -> str:
    if secret:
        suffix = "（留空保留现有值）" if current else ""
    else:
        suffix = f" [{current}]" if current else ""
    prompt = f"{label}{suffix}："
    try:
        value = getpass.getpass(prompt) if secret else input(prompt)
    except (EOFError, KeyboardInterrupt) as exc:
        raise JenkinsError("配置已取消") from exc
    return value.strip() or current


def write_env(path: Path, values: dict[str, str]) -> None:
    required = (
        "JENKINS_BASE_URL",
        "JENKINS_USER",
        "JENKINS_API_TOKEN",
    )
    ordered_names = list(required)
    ordered_names.extend(
        sorted(name for name in values if name not in required)
    )
    lines: list[str] = []
    for name in ordered_names:
        value = values.get(name, "")
        if not value:
            continue
        if "\n" in value or "\r" in value:
            raise JenkinsError(f"{name} 不能包含换行符")
        lines.append(f"{name}={value}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent == config_directory():
            path.parent.chmod(0o700)
        temporary = path.with_name(f"{path.name}.tmp")
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(path)
    except OSError as exc:
        raise JenkinsError(f"无法保存配置文件 {path}：{exc}") from exc


def run_setup(env_file: Path) -> None:
    current = load_env(env_file)
    print("配置 Jenkins CLI")
    print(f"配置文件：{env_file}")
    print("留空会保留已有值；API Token 输入时不会显示。")
    print("Token 在 Jenkins「用户 → 设置 → API Token」中生成。\n")
    base_url = _prompt(
        "Jenkins 根地址",
        current.get("JENKINS_BASE_URL", ""),
    ).rstrip("/")
    parsed = urlparse(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise JenkinsError(
            "Jenkins 根地址应类似 http://jenkins.example.com，"
            "不能包含查询参数"
        )
    user = _prompt("Jenkins 用户名", current.get("JENKINS_USER", ""))
    token = _prompt(
        "API Token",
        current.get("JENKINS_API_TOKEN", ""),
        secret=True,
    )
    if not user or not token:
        raise JenkinsError("用户名和 API Token 都不能为空")
    current.update(
        {
            "JENKINS_BASE_URL": base_url,
            "JENKINS_USER": user,
            "JENKINS_API_TOKEN": token,
        }
    )
    write_env(env_file, current)
    print(f"\n配置已保存：{env_file}")
    print("下一步运行：jks doctor")


def job_api_path(job: str) -> str:
    segments = [part for part in job.strip("/").split("/") if part]
    if not segments:
        raise JenkinsError("Job 名称不能为空")
    return "".join(f"/job/{quote(part, safe='')}" for part in segments)


class JenkinsClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        api_token: str,
        *,
        timeout_seconds: float = 20,
        trust_env: bool = False,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise JenkinsError("JENKINS_BASE_URL 必须是 HTTP(S) 地址")
        if not user or not api_token:
            raise JenkinsError(
                "请配置 JENKINS_USER 和 JENKINS_API_TOKEN"
            )
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        credential = base64.b64encode(
            f"{user}:{api_token}".encode()
        ).decode()
        self.auth_header = f"Basic {credential}"
        self.opener = (
            build_opener() if trust_env else build_opener(ProxyHandler({}))
        )
        self.version = ""

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        form: dict[str, str] | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        target = path if path.startswith("/") else f"/{path}"
        if params:
            target = f"{target}?{urlencode(params)}"
        headers = {"Authorization": self.auth_header}
        body = None
        if form is not None:
            body = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = Request(
            f"{self.base_url}{target}",
            data=body,
            headers=headers,
            method=method.upper(),
        )
        try:
            with self.opener.open(
                request,
                timeout=self.timeout_seconds,
            ) as response:
                raw = response.read()
                response_headers = {
                    key.lower(): value
                    for key, value in response.headers.items()
                }
        except HTTPError as exc:
            detail = f"HTTP {exc.code}"
            if exc.code == 401:
                detail = "认证失败，请检查用户名和 API Token"
            elif exc.code == 403:
                detail = "无权限访问，请检查账号授权"
            elif exc.code == 404:
                detail = "路径不存在，请检查 Job 名称（文件夹用 / 分隔）"
            raise JenkinsError(
                f"Jenkins 请求失败（{detail}）：{target}"
            ) from exc
        except URLError as exc:
            raise JenkinsError(f"无法连接 Jenkins：{exc.reason}") from exc
        self.version = response_headers.get("x-jenkins", self.version)
        return raw, response_headers

    def request_json(self, path: str, *, tree: str = "") -> Any:
        params = {"tree": tree} if tree else None
        raw, _ = self.request_raw("GET", path, params=params)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise JenkinsError("Jenkins 返回了非 JSON 响应") from exc

    def who_am_i(self) -> dict[str, Any]:
        value = self.request_json("/whoAmI/api/json")
        if not isinstance(value, dict):
            raise JenkinsError("Jenkins 用户信息格式异常")
        return value

    def jobs(self) -> list[dict[str, Any]]:
        tree = "jobs[name,url,color,jobs[name,url,color,jobs[name,url,color]]]"
        value = self.request_json("/api/json", tree=tree)
        rows: list[dict[str, Any]] = []

        def walk(items: list[dict[str, Any]], prefix: str) -> None:
            for item in items:
                name = str(item.get("name") or "")
                full_name = f"{prefix}/{name}" if prefix else name
                children = item.get("jobs")
                if isinstance(children, list):
                    walk(children, full_name)
                else:
                    rows.append(
                        {
                            "name": full_name,
                            "color": item.get("color"),
                            "url": item.get("url"),
                        }
                    )

        walk(value.get("jobs") or [], "")
        return rows

    def parameter_definitions(self, job: str) -> list[dict[str, Any]]:
        value = self.request_json(
            f"{job_api_path(job)}/api/json",
            tree=(
                "property[parameterDefinitions"
                "[name,type,description,choices,"
                "defaultParameterValue[value]]]"
            ),
        )
        for item in value.get("property") or []:
            definitions = item.get("parameterDefinitions")
            if isinstance(definitions, list):
                return definitions
        return []

    def build_summary(self, job: str, selector: str) -> dict[str, Any]:
        value = self.request_json(
            f"{job_api_path(job)}/{selector}/api/json",
            tree=(
                "number,result,building,timestamp,duration,url,"
                "actions[parameters[name,value],"
                "lastBuiltRevision[SHA1,branch[SHA1,name]]]"
            ),
        )
        parameters: dict[str, Any] = {}
        revision: dict[str, Any] = {}
        for action in value.get("actions") or []:
            for parameter in action.get("parameters") or []:
                parameters[str(parameter.get("name"))] = parameter.get(
                    "value"
                )
            built = action.get("lastBuiltRevision")
            if isinstance(built, dict) and built.get("SHA1"):
                branches = built.get("branch") or []
                revision = {
                    "sha1": built.get("SHA1"),
                    "ref": branches[0].get("name") if branches else None,
                }
        timestamp = int(value.get("timestamp") or 0)
        return {
            "job": job,
            "build": value.get("number"),
            "result": "BUILDING" if value.get("building") else value.get(
                "result"
            ),
            "started_at": (
                time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(timestamp / 1000),
                )
                if timestamp
                else None
            ),
            "parameters": parameters,
            "revision": revision or None,
            "url": value.get("url"),
        }

    def git_urls(self, job: str) -> list[str]:
        urls: list[str] = []
        # 优先取构建参数里声明的仓库地址（双仓库流水线：
        # 检出的是运维仓库，业务仓库在 GIT_URL 类参数中）
        try:
            summary = self.build_summary(job, "lastCompletedBuild")
            candidates = list(
                (summary.get("parameters") or {}).values()
            )
        except JenkinsError:
            candidates = []
        try:
            for item in self.parameter_definitions(job):
                candidates.append(
                    (item.get("defaultParameterValue") or {}).get("value")
                )
                candidates.append(item.get("description"))
        except JenkinsError:
            pass
        for value in candidates:
            text = str(value or "").strip()
            if text.endswith(".git") and (
                "://" in text or text.startswith("git@")
            ):
                urls.append(text)
        # 次选：最近构建检出的仓库地址（只需 Job/Read 权限）
        if not urls:
            for selector in ("lastCompletedBuild", "lastBuild"):
                try:
                    value = self.request_json(
                        f"{job_api_path(job)}/{selector}/api/json",
                        tree="actions[remoteUrls]",
                    )
                except JenkinsError:
                    continue
                for action in value.get("actions") or []:
                    for url in action.get("remoteUrls") or []:
                        if str(url).strip():
                            urls.append(str(url).strip())
                if urls:
                    break
        # 退回 config.xml（需要 ExtendedRead/Configure 权限）
        if not urls:
            raw, _ = self.request_raw(
                "GET",
                f"{job_api_path(job)}/config.xml",
            )
            head = raw[:4096].upper()
            if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
                raise JenkinsError("config.xml 含 DTD/实体声明，已拒绝解析")
            try:
                root = ElementTree.fromstring(raw)
            except ElementTree.ParseError as exc:
                raise JenkinsError("无法解析 Job 的 config.xml") from exc
            for element in root.iter():
                if element.tag.endswith("UserRemoteConfig"):
                    url_element = element.find("url")
                    if url_element is not None and (url_element.text or "").strip():
                        urls.append(url_element.text.strip())
        seen: set[str] = set()
        return [url for url in urls if not (url in seen or seen.add(url))]

    def trigger_build(
        self,
        job: str,
        parameters: dict[str, str],
    ) -> str:
        endpoint = "buildWithParameters" if parameters else "build"
        _, headers = self.request_raw(
            "POST",
            f"{job_api_path(job)}/{endpoint}",
            form=parameters or {"delay": "0sec"},
        )
        location = headers.get("location", "")
        if not location:
            raise JenkinsError("Jenkins 未返回排队地址")
        return location

    def queue_build_number(
        self,
        queue_url: str,
        *,
        wait_seconds: float = 60,
    ) -> int | None:
        path = urlparse(queue_url).path.rstrip("/")
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            value = self.request_json(f"{path}/api/json")
            executable = value.get("executable")
            if isinstance(executable, dict) and executable.get("number"):
                return int(executable["number"])
            if value.get("cancelled"):
                raise JenkinsError("构建在队列中被取消")
            time.sleep(2)
        return None

    def console_text(self, job: str, selector: str) -> str:
        raw, _ = self.request_raw(
            "GET",
            f"{job_api_path(job)}/{selector}/consoleText",
        )
        return raw.decode("utf-8", errors="replace")


def build_client(env_file: Path) -> tuple[JenkinsClient, dict[str, str]]:
    env = load_env(env_file)
    timeout_raw = setting(env, "JENKINS_TIMEOUT_SECONDS", "20")
    try:
        timeout_seconds = float(timeout_raw)
    except ValueError as exc:
        raise JenkinsError("JENKINS_TIMEOUT_SECONDS 必须是数字") from exc
    trust_env = setting(
        env,
        "JENKINS_TRUST_ENV",
        "false",
    ).lower() in {"1", "true", "yes", "on"}
    client = JenkinsClient(
        setting(env, "JENKINS_BASE_URL"),
        setting(env, "JENKINS_USER"),
        setting(env, "JENKINS_API_TOKEN"),
        timeout_seconds=timeout_seconds,
        trust_env=trust_env,
    )
    return client, env


def _doctor_line(status: str, label: str, detail: str) -> None:
    print(f"[{status:<4}] {label:<18} {detail}")


def run_doctor(env_file: Path) -> int:
    failures = 0
    env = load_env(env_file)
    print("Jenkins CLI 环境检查")
    print("=" * 72)

    if sys.version_info >= (3, 11):
        _doctor_line(
            "OK",
            "Python",
            f"{sys.version_info.major}.{sys.version_info.minor}."
            f"{sys.version_info.micro}",
        )
    else:
        failures += 1
        _doctor_line("FAIL", "Python", "需要 Python 3.11 或更高版本")

    if env_file.is_file():
        mode = env_file.stat().st_mode & 0o777
        if mode & 0o077:
            _doctor_line(
                "WARN",
                "配置文件权限",
                f"{env_file} 当前为 {mode:o}，建议执行 chmod 600",
            )
        else:
            _doctor_line("OK", "配置文件", str(env_file))
    elif all(
        setting(env, name)
        for name in ("JENKINS_BASE_URL", "JENKINS_USER", "JENKINS_API_TOKEN")
    ):
        _doctor_line("OK", "配置来源", "使用环境变量")
    else:
        failures += 1
        _doctor_line(
            "FAIL",
            "配置文件",
            f"未找到 {env_file}，请运行 jks setup",
        )

    try:
        client, env = build_client(env_file)
        identity = client.who_am_i()
        if not identity.get("authenticated"):
            raise JenkinsError("请求成功但未通过认证")
        _doctor_line(
            "OK",
            "Jenkins API",
            f"{identity.get('name')}"
            f"（Jenkins {client.version or '未知版本'}）",
        )
    except (JenkinsError, OSError) as exc:
        failures += 1
        _doctor_line("FAIL", "Jenkins API", str(exc))

    git_client = shutil.which("git")
    if git_client:
        _doctor_line("OK", "git 客户端", git_client)
    else:
        _doctor_line(
            "WARN",
            "git 客户端",
            "未找到 git；tags 命令不可用",
        )

    print("=" * 72)
    if failures:
        print(f"检查完成：{failures} 项必须修复。")
        return 1
    print("检查完成：必需项正常；WARN 为可选功能提示。")
    return 0


def emit_json(
    data: Any,
    *,
    ok: bool = True,
    compact: bool = False,
    stream: Any = sys.stdout,
) -> None:
    payload = {
        "schema_version": CLI_SCHEMA_VERSION,
        "ok": ok,
    }
    if ok:
        payload["data"] = data
    else:
        payload["error"] = data
    print(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":") if compact else None,
            indent=None if compact else 2,
        ),
        file=stream,
    )


def _natural_key(value: str) -> list[Any]:
    return [
        int(chunk) if chunk.isdigit() else chunk.lower()
        for chunk in re.split(r"(\d+)", value)
    ]


def _tag_sort_key(tag: str) -> tuple[int, list[Any]]:
    # 优先按结尾时间戳排序（如 release_202401011200），无时间戳的排最前
    matched = re.search(r"(\d{10,})$", tag)
    return (int(matched.group(1)) if matched else 0, _natural_key(tag))


def _git_executable() -> str:
    found = shutil.which("git")
    if found:
        return found
    for candidate in ("/usr/bin/git", "/opt/homebrew/bin/git"):
        if Path(candidate).is_file():
            return candidate
    raise JenkinsError("未找到 git，无法列出仓库 tag")


def list_remote_tags(repo_url: str, timeout_seconds: float) -> list[str]:
    command = [_git_executable(), "ls-remote", "--tags", repo_url]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=max(timeout_seconds, 30),
            check=False,
        )
    except FileNotFoundError as exc:
        raise JenkinsError("未找到 git，无法列出仓库 tag") from exc
    except subprocess.TimeoutExpired as exc:
        raise JenkinsError(f"git ls-remote 超时：{repo_url}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()
        raise JenkinsError(
            f"git ls-remote 失败（{repo_url}）："
            f"{detail[-1] if detail else '未知错误'}"
        )
    tags: list[str] = []
    for line in completed.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        ref = parts[1].strip()
        if not ref.startswith("refs/tags/") or ref.endswith("^{}"):
            continue
        tags.append(ref[len("refs/tags/"):])
    return sorted(set(tags), key=_tag_sort_key)


def parse_build_parameters(items: list[str]) -> dict[str, str]:
    parameters: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise JenkinsError(f"参数格式应为 NAME=VALUE：{item}")
        name, value = item.split("=", 1)
        name = name.strip()
        if not name:
            raise JenkinsError(f"参数名不能为空：{item}")
        parameters[name] = value
    return parameters


def confirm_deploy(job: str, parameters: dict[str, str]) -> None:
    detail = (
        json.dumps(parameters, ensure_ascii=False)
        if parameters
        else "（无参数）"
    )
    print(f"即将触发构建：{job}")
    print(f"参数：{detail}")
    try:
        answer = input("确认发布？输入 yes 继续：")
    except (EOFError, KeyboardInterrupt) as exc:
        raise JenkinsError("发布已取消") from exc
    if answer.strip().lower() not in {"y", "yes"}:
        raise JenkinsError("发布已取消")


ERROR_LOG_PATTERN = re.compile(
    r"(?i)(?:\b(?:ERROR|FATAL|FAILURE|FAILED|Exception|Traceback)\b"
    r"|BUILD FAILED|Caused by:|npm ERR!|exit code [1-9])"
)


def extract_error_snippets(
    text: str,
    *,
    context_before: int = 3,
    context_after: int = 8,
    max_lines: int = 160,
) -> tuple[str, int]:
    lines = text.splitlines()
    matches = [idx for idx, line in enumerate(lines) if ERROR_LOG_PATTERN.search(line)]
    if not matches:
        return "", 0
    windows: list[list[int]] = []
    for idx in matches:
        start = max(0, idx - context_before)
        end = min(len(lines) - 1, idx + context_after)
        if windows and start <= windows[-1][1] + 1:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])
    rendered: list[str] = []
    for block_idx, (start, end) in enumerate(windows):
        if block_idx > 0:
            rendered.append("---")
        for line_idx in range(start, end + 1):
            rendered.append(f"L{line_idx + 1}: {lines[line_idx]}")
    if max_lines > 0 and len(rendered) > max_lines:
        rendered = rendered[-max_lines:]
    return "\n".join(rendered), len(matches)


def resolve_jobs(
    args: argparse.Namespace,
    env: dict[str, str],
    *,
    allow_multiple: bool = False,
) -> list[str]:
    seen: set[str] = set()
    jobs: list[str] = []
    for raw in args.job:
        name = str(raw or "").strip()
        if name and name not in seen:
            seen.add(name)
            jobs.append(name)
    if not jobs:
        default_job = setting(env, "JENKINS_DEFAULT_JOB")
        if default_job:
            jobs.append(default_job)
    if not jobs:
        raise JenkinsError("请传入 --job，或在配置中设置 JENKINS_DEFAULT_JOB")
    if len(jobs) > 1 and not allow_multiple:
        raise JenkinsError(f"{args.command} 子命令仅支持单个 --job")
    return jobs


def watch_build(
    client: JenkinsClient,
    job: str,
    build_number: int,
    *,
    timeout_seconds: float = 180.0,
    progress_interval: float = 5.0,
) -> dict[str, Any]:
    deadline = (
        time.monotonic() + timeout_seconds
        if timeout_seconds > 0
        else None
    )
    interval = max(1.0, float(progress_interval))
    last_progress_at = time.monotonic()
    print(f"等待构建完成… {job} #{build_number}", file=sys.stderr)
    while True:
        summary = client.build_summary(job, str(build_number))
        if summary["result"] != "BUILDING":
            return summary
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            return {
                **summary,
                "timed_out": True,
                "timeout_seconds": timeout_seconds,
            }
        if now - last_progress_at >= interval:
            print(f"构建中… {job} #{build_number}", file=sys.stderr)
            last_progress_at = now
        sleep_for = 5.0
        if deadline is not None:
            sleep_for = min(sleep_for, max(0.2, deadline - now))
        time.sleep(sleep_for)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="使用 Jenkins API Token 查询与触发构建"
    )
    parser.add_argument(
        "command",
        choices=(
            "menu",
            "setup",
            "doctor",
            "status",
            "jobs",
            "params",
            "current",
            "tags",
            "deploy",
            "log",
        ),
        nargs="?",
        default="menu",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=default_env_file(),
    )
    parser.add_argument(
        "--job",
        action="append",
        default=[],
        help="Job 名称（current/params 可重复传入以并发查询）；文件夹内用 / 分隔",
    )
    parser.add_argument(
        "--build",
        default="lastSuccessfulBuild",
        help="构建编号或选择器，默认 lastSuccessfulBuild",
    )
    parser.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="deploy 的构建参数，可重复传入",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=30,
        help="tags 输出条数上限，默认 30",
    )
    parser.add_argument(
        "--tail",
        type=int,
        default=0,
        help="log 只输出末尾 N 行（非交互模式默认 120）",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="log 输出完整控制台日志，不做非交互尾部截断",
    )
    parser.add_argument(
        "--errors",
        action="store_true",
        help="log 仅提取错误/异常关键词及上下文片段",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="deploy 时跳过确认",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="deploy 后轮询直到构建结束",
    )
    parser.add_argument(
        "--watch-timeout",
        type=float,
        default=180.0,
        help="deploy --watch 轮询超时秒数（默认 180，0 表示不限制）",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="机器调用时输出单行 JSON",
    )
    args = parser.parse_args()
    machine_command = args.command in {
        "status",
        "jobs",
        "params",
        "current",
        "tags",
        "deploy",
    }

    try:
        if args.command == "setup":
            run_setup(args.env_file)
            return
        if args.command == "doctor":
            raise SystemExit(run_doctor(args.env_file))
        client, env = build_client(args.env_file)
        if args.command == "menu":
            from jenkins_menu import run_menu

            raise SystemExit(
                run_menu(client, env, list_tags=list_remote_tags)
            )
        if args.command == "status":
            identity = client.who_am_i()
            emit_json(
                {
                    "name": identity.get("name"),
                    "authenticated": identity.get("authenticated"),
                    "base_url": client.base_url,
                    "jenkins_version": client.version,
                },
                compact=args.compact,
            )
            return
        if args.command == "jobs":
            emit_json(client.jobs(), compact=args.compact)
            return
        jobs = resolve_jobs(
            args,
            env,
            allow_multiple=args.command in {"params", "current"},
        )
        if args.command == "params":
            def fetch_params(target_job: str) -> list[dict[str, Any]]:
                return [
                    {
                        "name": item.get("name"),
                        "type": item.get("type"),
                        "default": (
                            item.get("defaultParameterValue") or {}
                        ).get("value"),
                        "choices": item.get("choices"),
                        "description": item.get("description"),
                    }
                    for item in client.parameter_definitions(target_job)
                ]

            if len(jobs) == 1:
                emit_json(fetch_params(jobs[0]), compact=args.compact)
                return

            def load_params_item(target_job: str) -> dict[str, Any]:
                try:
                    return {"job": target_job, "ok": True, "data": fetch_params(target_job)}
                except (JenkinsError, OSError) as exc:
                    return {"job": target_job, "ok": False, "error": str(exc)}

            with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
                batch_rows = list(pool.map(load_params_item, jobs))
            emit_json(batch_rows, compact=args.compact)
            return
        if args.command == "current":
            if len(jobs) == 1:
                emit_json(
                    client.build_summary(jobs[0], args.build),
                    compact=args.compact,
                )
                return

            def load_current_item(target_job: str) -> dict[str, Any]:
                try:
                    return {
                        "job": target_job,
                        "ok": True,
                        "data": client.build_summary(target_job, args.build),
                    }
                except (JenkinsError, OSError) as exc:
                    return {"job": target_job, "ok": False, "error": str(exc)}

            with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
                batch_rows = list(pool.map(load_current_item, jobs))
            emit_json(batch_rows, compact=args.compact)
            return
        job = jobs[0]
        if args.command == "tags":
            repositories = client.git_urls(job)
            if not repositories:
                raise JenkinsError(
                    "Job 配置中未找到 git 仓库地址；"
                    "可改用 params 查看候选参数"
                )
            rows = [
                {
                    "repository": repo_url,
                    "tags": list_remote_tags(
                        repo_url,
                        client.timeout_seconds,
                    )[-args.limit:],
                }
                for repo_url in repositories
            ]
            emit_json(rows, compact=args.compact)
            return
        if args.command == "deploy":
            parameters = parse_build_parameters(args.param)
            if not args.yes:
                confirm_deploy(job, parameters)
            queue_url = client.trigger_build(job, parameters)
            build_number = client.queue_build_number(queue_url)
            result: dict[str, Any] = {
                "job": job,
                "parameters": parameters,
                "queue_url": queue_url,
                "build": build_number,
            }
            if build_number and args.watch:
                summary = watch_build(
                    client,
                    job,
                    build_number,
                    timeout_seconds=args.watch_timeout,
                    progress_interval=15.0 if args.compact else 5.0,
                )
                result["result"] = summary["result"]
                result["url"] = summary["url"]
                if summary.get("timed_out"):
                    result["timed_out"] = True
                    result["timeout_seconds"] = summary.get("timeout_seconds")
            elif build_number:
                result["url"] = (
                    f"{client.base_url}"
                    f"{job_api_path(job)}/{build_number}/"
                )
            else:
                result["note"] = "仍在队列中，可稍后用 current 查询"
            emit_json(result, compact=args.compact)
            return
        if args.command == "log":
            text = client.console_text(job, args.build)
            lines = text.splitlines()
            if args.errors:
                snippet, match_count = extract_error_snippets(text)
                if match_count > 0:
                    print(snippet)
                else:
                    print(
                        "[jks] 未匹配到典型错误关键词，输出末尾 60 行",
                        file=sys.stderr,
                    )
                    print("\n".join(lines[-60:]))
                return
            if args.tail > 0:
                lines = lines[-args.tail:]
            elif not args.all and not sys.stdout.isatty() and len(lines) > 120:
                print(
                    f"[jks] 日志共 {len(lines)} 行，非交互模式默认展示末尾 120 行；"
                    "如需完整日志请加 --all 或 --tail N",
                    file=sys.stderr,
                )
                lines = lines[-120:]
            print("\n".join(lines))
            return
    except (JenkinsError, OSError) as exc:
        if machine_command:
            emit_json(
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                },
                ok=False,
                compact=args.compact,
                stream=sys.stderr,
            )
            raise SystemExit(1)
        parser.exit(1, f"错误：{exc}\n")


if __name__ == "__main__":
    main()
