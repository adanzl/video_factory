"""在 gevent 环境中通过原生线程执行阻塞任务与外部命令。

主进程使用 gevent（main.py：``subprocess=True, thread=False``）。
外部命令统一走 ``run_subprocess_safe`` / ``run_subprocess_cmd``（独立 supervisor），
不要在 OS 线程里直接 ``subprocess.run``：会与 hub 的 SIGCHLD 冲突，
留下僵尸进程并卡在 pipe read。

注意：gevent hub 跑在主线程上，主线程里 thread.join 会卡死所有接口；
等待子线程结果时必须轮询 + gevent.sleep 让出 hub。
"""
from __future__ import annotations

import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from queue import Empty
from typing import Any, Iterator, Optional, TypeVar

_T = TypeVar("_T")


def hub_safe_lock() -> Any:
    """gevent hub 上可让出的锁。

    main.py 是 ``monkey.patch_all(..., thread=False)``，``threading.Lock`` 是真实
    OS 锁：greenlet A 持锁并 yield 后，greenlet B 再 ``acquire()`` 会堵死整个 hub
    （接口全部无响应）。共享状态一律用 gevent 的 Semaphore。
    """
    try:
        from gevent.lock import Semaphore

        return Semaphore(1)
    except ImportError:  # pragma: no cover - gevent 是运行依赖
        return threading.Lock()


def run_in_background(func: Callable[[], None], *, daemon: bool = True) -> None:
    """后台 greenlet 执行，不等待结果。

    使用 gevent.spawn 而非 threading.Thread，避免 OS 线程调用
    gevent-patched socket 导致 hub 事件循环卡死。
    """
    try:
        import gevent
        gevent.spawn(func)
    except ImportError:
        threading.Thread(target=func, daemon=daemon).start()


def subprocess_gevent_patched() -> bool:
    """主进程是否已对 subprocess 做 gevent monkey patch。"""
    try:
        from gevent.monkey import is_module_patched

        return bool(is_module_patched("subprocess"))
    except ImportError:
        return False


def _original_subprocess_attr(name: str, current: Any) -> Any:
    """取 gevent 保存的原生符号；Linux 上还需补回被置空的 _fork_exec。"""
    from gevent.monkey import get_original

    try:
        original = get_original("subprocess", name)
    except (AttributeError, KeyError, TypeError):
        original = None
    if original is not None:
        return original
    if name == "_posixsubprocess":
        try:
            import _posixsubprocess as posix_mod

            return posix_mod
        except ImportError:
            return current
    if name == "_fork_exec":
        try:
            import _posixsubprocess as posix_mod

            return getattr(posix_mod, "fork_exec", current)
        except ImportError:
            return current
    return current


@contextmanager
def unpatched_subprocess() -> Iterator[None]:
    """在 OS 线程内临时恢复原生 subprocess。

    gevent ``patch(subprocess=True)`` 不只替换 Popen/run，还会把 Linux 的
    ``subprocess._fork_exec`` / ``_posixsubprocess`` 置成 ``None``。
    只还原公开 API 时，原生 Popen 会报 ``'NoneType' object is not callable``。
    """
    if not subprocess_gevent_patched():
        yield
        return

    import subprocess as sp

    saved: dict[str, Any] = {}
    names = (
        "Popen",
        "run",
        "call",
        "check_call",
        "check_output",
        "_fork_exec",
        "_posixsubprocess",
    )
    for name in names:
        if not hasattr(sp, name):
            continue
        current = getattr(sp, name)
        original = _original_subprocess_attr(name, current)
        if original is not None and original is not current:
            saved[name] = current
            setattr(sp, name, original)
    try:
        yield
    finally:
        for name, patched in saved.items():
            setattr(sp, name, patched)


def run_subprocess_cmd(
    cmd: Sequence[str],
    *,
    timeout: float | None = 600.0,
    check: bool = True,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """子进程统一入口。

    gevent ``subprocess=True`` 时，不论 hub / OS 线程都走 ``run_subprocess_safe``
   （os.system 启动独立 supervisor）。OS 线程里直接 ``subprocess.run`` 会与 hub 的 SIGCHLD 抢信号，
    留下僵尸进程并卡在 pipe read（历史片头 / 本次 H0b 同根因）。
    """
    # POSIX CLI 也须回收整个进程组；标准 subprocess.run 超时只杀直接子进程。
    if sys.platform != "win32" or subprocess_gevent_patched():
        code, stdout, stderr = run_subprocess_safe(
            list(cmd),
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
    else:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
            cwd=cwd,
            env=env,
        )
        code = int(proc.returncode)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
    if check and code != 0:
        detail = (stderr or stdout or "").strip() or f"exit {code}"
        raise RuntimeError(f"command failed: {detail}")
    return code, stdout, stderr


def run_in_os_thread(func: Callable[[], None], *, daemon: bool = True) -> None:
    """CPU / 子进程密集任务：真 OS 线程，避免占满 gevent hub。

    适用于转写、OCR、大批量 LLM 等长时间不 yield 的工作。
    调用方须在 func 内自行建立 Flask ``app_context``。
    外部命令须走 ``run_subprocess_cmd`` / ``run_subprocess_safe``，
    不要在线程里直接 ``subprocess.run``（会与 gevent SIGCHLD 冲突）。
    """
    threading.Thread(target=func, daemon=daemon).start()


def _on_gevent_hub() -> bool:
    """gevent WSGI 的请求处理跑在主线程，join 会阻塞整个 hub。"""
    return threading.current_thread() is threading.main_thread()


def _hub_sleep(seconds: float) -> None:
    try:
        from gevent import sleep as gevent_sleep

        gevent_sleep(seconds)
    except ImportError:
        time.sleep(seconds)


def wait_futures_hub(
    futures: Iterable[Future[_T]],
    *,
    poll_sec: float = 0.02,
    timeout: float | None = None,
) -> list[Future[_T]]:
    """等待 ProcessPool / ThreadPool future；gevent hub 上轮询让出。"""
    pending = {f for f in futures if not f.done()}
    if not pending:
        return list(futures)

    deadline = time.time() + timeout if timeout is not None else None
    while pending:
        done_now = {f for f in pending if f.done()}
        pending -= done_now
        if not pending:
            break
        if deadline is not None and time.time() > deadline:
            raise TimeoutError("wait_futures_hub timed out")
        if _on_gevent_hub():
            _hub_sleep(poll_sec)
        else:
            time.sleep(poll_sec)
    return list(futures)


def _wait_worker_thread(
    thread: threading.Thread,
    *,
    result_q: queue.Queue[tuple[int, str, str]],
    error_q: queue.Queue[BaseException],
    timeout: float | None,
    cmd_label: str,
) -> tuple[int, str, str]:
    """等待工作线程结束；在 gevent hub 上轮询，避免 thread.join 卡死接口。

    timeout 为 None 时一直等到线程结束，不按秒数中断。
    """
    wait = None if timeout is None else timeout + 5.0
    deadline = None if wait is None else time.time() + wait

    def _drain_queues() -> tuple[int, str, str] | None:
        try:
            raise error_q.get_nowait()
        except Empty:
            pass
        try:
            return result_q.get_nowait()
        except Empty:
            return None

    if _on_gevent_hub():
        while thread.is_alive():
            if deadline is not None and time.time() > deadline:
                raise TimeoutError(f"命令执行超时: {cmd_label}")
            ready = _drain_queues()
            if ready is not None:
                return ready
            _hub_sleep(0.01)
    else:
        thread.join(timeout=wait)
        if wait is not None and thread.is_alive():
            raise TimeoutError(f"命令执行超时: {cmd_label}")

    try:
        raise error_q.get_nowait()
    except Empty:
        pass

    ready = _drain_queues()
    if ready is not None:
        return ready

    raise TimeoutError(f"命令执行超时或进程异常退出: {cmd_label}")


def run_subprocess_safe(
    cmd: Sequence[str],
    *,
    timeout: float | None = 30.0,
    env: Optional[dict[str, str]] = None,
    cwd: Optional[str] = None,
) -> tuple[int, str, str]:
    """在线程中用独立 supervisor + 临时文件执行命令，绕过 gevent 的 patch。

    Returns:
        (returncode, stdout, stderr)
    """
    cmd_label = " ".join(cmd)
    result_queue: queue.Queue[tuple[int, str, str]] = queue.Queue(maxsize=1)
    error_queue: queue.Queue[BaseException] = queue.Queue(maxsize=1)

    def _run() -> None:
        try:
            _run_with_os_system(list(cmd), timeout, env, cwd, result_queue, error_queue)
        except BaseException as exc:
            error_queue.put(exc)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return _wait_worker_thread(
        thread,
        result_q=result_queue,
        error_q=error_queue,
        # supervisor 负责超时及进程回收；不能在它清理完之前返回。
        timeout=None,
        cmd_label=cmd_label,
    )


def _run_with_os_system(
    cmd_list: list[str],
    timeout_val: float | None,
    env_dict: Optional[dict[str, str]],
    cwd_path: Optional[str],
    result_q: queue.Queue[tuple[int, str, str]],
    error_q: queue.Queue[BaseException],
) -> None:
    stdout_path: str | None = None
    stderr_path: str | None = None
    returncode_path: str | None = None
    extra_cleanup: list[str | None] = []

    try:
        with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".stdout") as tmp_stdout:
            stdout_path = tmp_stdout.name
        with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".stderr") as tmp_stderr:
            stderr_path = tmp_stderr.name
        with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".returncode") as tmp_rc:
            returncode_path = tmp_rc.name

        shell_cmd = _build_shell_command(
            cmd_list,
            env_dict,
            cwd_path,
            stdout_path,
            stderr_path,
            returncode_path,
        )
        # Windows 上 _build_shell_command 返回 .bat 文件路径，需一并清理
        if sys.platform == "win32" and shell_cmd.endswith(".bat"):
            extra_cleanup.append(shell_cmd)
        returncode = _execute_with_timeout(shell_cmd, timeout_val, cmd_list, error_q)
        if returncode is None:
            _cleanup_temp_files(extra_cleanup)
            return

        final_returncode = _read_returncode(returncode_path, returncode)
        stdout = _read_file_safe(stdout_path)
        stderr = _read_file_safe(stderr_path)
        result_q.put((final_returncode, stdout, stderr))
    except BaseException as exc:
        error_q.put(exc)
    finally:
        _cleanup_temp_files([stdout_path, stderr_path, returncode_path] + extra_cleanup)


def _build_shell_command(
    cmd_list: list[str],
    env_dict: Optional[dict[str, str]],
    cwd_path: Optional[str],
    stdout_path: str,
    stderr_path: str,
    returncode_path: str,
) -> str:
    if sys.platform == "win32":
        # Windows cmd.exe 不识别单引号，需用双引号（list2cmdline）
        quoted_cmd = subprocess.list2cmdline(cmd_list)
        return _build_windows_command(
            quoted_cmd,
            env_dict,
            cwd_path,
            stdout_path,
            stderr_path,
            returncode_path,
        )
    quoted_cmd = " ".join(shlex.quote(arg) for arg in cmd_list)
    return _build_unix_command(
        quoted_cmd,
        env_dict,
        cwd_path,
        stdout_path,
        stderr_path,
        returncode_path,
    )


def _build_windows_command(
    quoted_cmd: str,
    env_dict: Optional[dict[str, str]],
    cwd_path: Optional[str],
    stdout_path: str,
    stderr_path: str,
    returncode_path: str,
) -> str:
    """Windows: 写临时 bat 文件执行，避免 cmd /c 嵌套引号导致 && 失效。"""
    bat_path = tempfile.mktemp(suffix=".bat")
    lines: list[str] = ["@echo off"]
    if cwd_path:
        lines.append(f'cd /d "{cwd_path}"')
    if env_dict:
        for key, value in env_dict.items():
            lines.append(f'set {key}={value}')
    # bat 会吃掉单个 %（如 ffmpeg 的 frame_%04d.png），命令本体需写成 %%
    safe_cmd = quoted_cmd.replace("%", "%%")
    lines.append(f'{safe_cmd} > "{stdout_path}" 2> "{stderr_path}"')
    lines.append(
        f'if %ERRORLEVEL% EQU 0 (echo 0 > "{returncode_path}") '
        f'else (echo %ERRORLEVEL% > "{returncode_path}")'
    )
    with open(bat_path, "w", encoding="utf-8") as f:
        f.write("\r\n".join(lines))
    return bat_path


def _build_unix_command(
    quoted_cmd: str,
    env_dict: Optional[dict[str, str]],
    cwd_path: Optional[str],
    stdout_path: str,
    stderr_path: str,
    returncode_path: str,
) -> str:
    env_cmd = ""
    if env_dict:
        env_cmd = "env " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env_dict.items()) + " "
    cd_cmd = f"cd {shlex.quote(cwd_path)} && " if cwd_path else ""
    full_cmd = (
        f"{cd_cmd}({env_cmd}{quoted_cmd} > {shlex.quote(stdout_path)} "
        f"2> {shlex.quote(stderr_path)}); echo $? > {shlex.quote(returncode_path)}"
    )
    return f"sh -c {shlex.quote(full_cmd)}"


# 通过新解释器执行，确保 Popen/wait 不受服务中的 gevent/SIGCHLD patch 影响。
# 不在服务里临时还原 subprocess，避免影响其他并发请求。
_SUBPROCESS_SUPERVISOR = """
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

command, timeout_text, outcome_path = sys.argv[1:]
timeout = float(timeout_text) if timeout_text else None
if sys.platform.startswith("linux"):
    # 独立 supervisor 收养并回收孤儿后代，不改变服务的子进程管理。
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER failed")
process = subprocess.Popen(command, shell=True, start_new_session=True)
timed_out = False
try:
    process.wait(timeout=timeout)
except subprocess.TimeoutExpired:
    timed_out = True
    # setsid 保证 PGID == PID，绝不向服务进程组发送信号。
    # TERM 后不 poll/wait，保留 leader PID，避免组号被复用。
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    time.sleep(0.2)
    # 即使 leader 已退出，也要杀掉忽略 TERM 的后代。
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    if sys.platform.startswith("linux"):
        while True:
            try:
                child, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if child:
                continue
            # 后代可能自行 setsid 逃出原组，但父进程退出后仍会被本
            # supervisor 收养。只处理自己的直接子进程，避免无限等待。
            children = Path(f"/proc/self/task/{os.getpid()}/children").read_text().split()
            for value in children:
                try:
                    os.kill(int(value), signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.01)
with open(outcome_path, "w", encoding="utf-8") as outcome:
    outcome.write("timeout" if timed_out else "done")
code = process.returncode
sys.exit(code if code >= 0 else 128 - code)
"""


def _execute_with_timeout(
    shell_cmd: str,
    timeout_val: float | None,
    cmd_list: list[str],
    error_q: queue.Queue[BaseException],
) -> int | None:
    if sys.platform == "win32":
        # 保留 Windows 既有 os.system + 线程等待行为。
        results: queue.Queue[int | BaseException] = queue.Queue(maxsize=1)

        def run_cmd() -> None:
            try:
                results.put(os.system(shell_cmd))
            except BaseException as exc:
                results.put(exc)

        cmd_thread = threading.Thread(target=run_cmd, daemon=True)
        cmd_thread.start()
        cmd_thread.join(timeout=timeout_val)
        if cmd_thread.is_alive():
            error_q.put(TimeoutError(f"命令执行超时: {' '.join(cmd_list)}"))
            return None
        result = results.get_nowait()
        if isinstance(result, BaseException):
            error_q.put(result)
            return None
        return result

    with tempfile.NamedTemporaryFile(delete=False, suffix=".outcome") as outcome:
        outcome_path = outcome.name
    try:
        supervisor_cmd = [
            sys.executable,
            "-c",
            _SUBPROCESS_SUPERVISOR,
            shell_cmd,
            "" if timeout_val is None else str(timeout_val),
            outcome_path,
        ]
        returncode = os.system(shlex.join(supervisor_cmd))
        outcome_text = _read_file_safe(outcome_path)
        if outcome_text == "timeout":
            error_q.put(TimeoutError(f"命令执行超时: {' '.join(cmd_list)}"))
            return None
        if outcome_text != "done":
            raise RuntimeError(f"命令 supervisor 异常退出: {returncode}")
        return returncode
    finally:
        _cleanup_temp_files([outcome_path])


def _read_returncode(returncode_path: str | None, system_returncode: int | None) -> int:
    if returncode_path:
        try:
            with open(returncode_path, encoding="utf-8") as handle:
                returncode_str = handle.read().strip()
                if returncode_str.isdigit():
                    return int(returncode_str)
        except OSError:
            pass

    if system_returncode is not None:
        if sys.platform == "win32":
            return system_returncode
        return system_returncode >> 8 if system_returncode else 0

    return 0


def _read_file_safe(file_path: str | None) -> str:
    if not file_path:
        return ""
    try:
        with open(file_path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def _cleanup_temp_files(file_paths: list[str | None]) -> None:
    for file_path in file_paths:
        if not file_path:
            continue
        try:
            os.unlink(file_path)
        except OSError:
            pass
