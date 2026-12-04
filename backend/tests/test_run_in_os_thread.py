"""run_in_os_thread 在 gevent 环境下的集成验证。"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from shutil import copyfile

import pytest

_BACKEND = Path(__file__).resolve().parents[1]


def _run_gevent_simulation_script(tmp_path: Path, empty_database: Path) -> subprocess.CompletedProcess[str]:
    db_path = tmp_path / "sim.db"
    copyfile(empty_database, db_path)
    script = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(_BACKEND)!r})

        from gevent import monkey
        monkey.patch_all(subprocess=True, thread=False, queue=False)

        import threading
        import time

        import gevent
        from gevent import sleep as gevent_sleep

        from pathlib import Path

        from app.config import config
        config.sqlite_path = Path({str(db_path)!r})
        config.log_dir = Path({str(tmp_path / 'logs')!r})
        from app.core import create_app
        from app.repositories import repo_gold_story
        from app.repositories.database import get_app
        from app.utils.async_util import _on_gevent_hub, run_in_os_thread

        errors: list[str] = []
        hub_ticks: list[float] = []
        done = threading.Event()

        def simulate() -> None:
            app = create_app()

            def worker() -> None:
                try:
                    if _on_gevent_hub():
                        errors.append("worker must run off gevent hub")
                        return
                    with get_app().app_context():
                        outcome = repo_gold_story.insert_pending(
                            source="bili",
                            source_id="BV1OSTHREAD01",
                            url="https://www.bilibili.com/video/BV1OSTHREAD01",
                            title="os thread sim",
                        )
                        if outcome.get("action") != "insert":
                            errors.append(f"unexpected insert outcome: {{outcome}}")
                        # 模拟 whisper/ffmpeg 阻塞
                        time.sleep(1.2)
                        row = repo_gold_story.get_by_source_id(source_id="BV1OSTHREAD01")
                        if row is None:
                            errors.append("row missing after insert")
                except Exception as exc:
                    errors.append(f"worker failed: {{exc!r}}")
                finally:
                    done.set()

            def hub_counter() -> None:
                for _ in range(30):
                    hub_ticks.append(time.time())
                    gevent_sleep(0.05)

            with app.app_context():
                run_in_os_thread(worker)
                counter = gevent.spawn(hub_counter)
                deadline = time.time() + 8
                while not done.is_set() and time.time() < deadline:
                    gevent_sleep(0.05)
                if not done.is_set():
                    errors.append("worker timeout")
                gevent.joinall([counter], timeout=2)

            if len(hub_ticks) < 10:
                errors.append(f"hub not responsive: ticks={{len(hub_ticks)}}")
            if errors:
                print("FAIL", "; ".join(errors))
                raise SystemExit(1)
            print("PASS ticks={{}}".format(len(hub_ticks)))

        simulate()
        """
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_BACKEND),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_run_in_os_thread_gevent_hub_stays_responsive_with_db(tmp_path: Path, empty_database: Path) -> None:
    """子线程写库 + 阻塞 sleep 时，hub greenlet 仍应能调度。"""
    proc = _run_gevent_simulation_script(tmp_path, empty_database)
    assert proc.returncode == 0, (
        f"simulation failed\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "PASS" in proc.stdout


def test_run_in_os_thread_subprocess_off_hub(app_ctx) -> None:
    """gevent patch 下 OS 线程应走 run_subprocess_cmd（safe），不能裸 subprocess.run。"""
    from app.utils.async_util import _on_gevent_hub, run_in_os_thread, run_subprocess_cmd

    done = threading.Event()
    result: dict[str, object] = {}

    def worker() -> None:
        from app.repositories.database import get_app

        with get_app().app_context():
            result["on_hub"] = _on_gevent_hub()
            if _on_gevent_hub():
                result["subprocess_ok"] = False
                done.set()
                return
            code, out, _err = run_subprocess_cmd(
                [sys.executable, "-c", "print('ok')"],
                timeout=10,
                check=True,
            )
            result["subprocess_ok"] = code == 0 and out.strip() == "ok"
        done.set()

    run_in_os_thread(worker)
    assert done.wait(timeout=5), "worker did not finish"
    assert result.get("on_hub") is False
    assert result.get("subprocess_ok") is True


def test_gold_story_reimport_worker_runs_in_os_thread(app_ctx, monkeypatch) -> None:
    """金故事 reimport：OS 线程内应能更新 _REIMPORT_STATE。"""
    from app.services.gold_story import gold_story_mgr as mgr_mod

    mgr_mod.reset_collect_state()
    finished = threading.Event()
    captured: dict[str, object] = {}

    def fake_reimport(**_kwargs):
        time.sleep(0.3)
        return {
            "requested": 1,
            "updated": 1,
            "inserted": 0,
            "rejected": 0,
            "failed": 0,
            "ok": 1,
            "results": [{"id": 1, "source_id": "BV1TEST", "action": "ok"}],
        }

    monkeypatch.setattr(mgr_mod, "reimport_stories", fake_reimport)

    real_run = mgr_mod.run_in_os_thread

    def capture_and_run(func, **kwargs):
        captured["func"] = func
        real_run(func, **kwargs)

    monkeypatch.setattr(mgr_mod, "run_in_os_thread", capture_and_run)

    mgr_mod.gold_story_mgr.reimport(source_ids=["BV1TEST"])
    assert "func" in captured

    worker = threading.Thread(target=captured["func"])  # type: ignore[arg-type]
    worker.start()
    assert worker.is_alive()

    # 主线程（pytest）在 worker 阻塞期间仍可继续
    time.sleep(0.05)
    status = mgr_mod.gold_story_mgr.reimport_status()
    assert status["status"] == "running"

    worker.join(timeout=5)
    assert not worker.is_alive()
    status = mgr_mod.gold_story_mgr.reimport_status()
    assert status["status"] == "done"
    assert status["ok"] == 1
    finished.set()
    assert finished.is_set()


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux /proc process states")
@pytest.mark.parametrize("patched", [False, True], ids=["native", "gevent"])
@pytest.mark.parametrize("off_hub", [False, True], ids=["hub", "os-thread"])
def test_subprocess_timeout_reaps_owned_tree(tmp_path: Path, patched: bool, off_hub: bool) -> None:
    """真实 patch 下验证进程组回收、hub 调度与正常命令的返回契约。"""
    script = textwrap.dedent(
        r'''
        import json
        import os
        import signal
        import subprocess
        import sys
        import threading
        import time
        from pathlib import Path

        backend, directory, patched, off_hub = sys.argv[1:]
        sys.path.insert(0, backend)
        if patched == "True":
            from gevent import monkey
            monkey.patch_all(subprocess=True, thread=False, queue=False)
        import gevent
        from app.utils.async_util import run_subprocess_cmd, run_subprocess_safe

        directory = Path(directory)
        # 所有输出及 safe 内部临时文件都留在本次 test-case 目录。
        import tempfile
        tempfile.tempdir = str(directory)
        run = run_subprocess_cmd
        ticks = []
        stopped = threading.Event()
        errors = []

        def ticker():
            while not stopped.is_set():
                ticks.append(time.monotonic())
                gevent.sleep(0.01)

        def state(pid):
            try:
                return Path(f"/proc/{pid}/stat").read_text().split(")", 1)[1].split()[0]
            except FileNotFoundError:
                return "gone"

        def live(pid):
            return state(pid) not in {"gone", "Z", "X"}

        # 独立于待超时进程组的对照进程，不应被组信号误杀。
        sentinel = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        leaf = "\n".join([
            "import json,os,signal,sys,time",
            "from pathlib import Path",
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)",
            "ready = Path(sys.argv[1]); pending = ready.with_suffix('.writing')",
            "pending.write_text(json.dumps({'pid':os.getpid(),'pgid':os.getpgrp(),'sid':os.getsid(0)})); pending.replace(ready)",
            "time.sleep(30)",
        ])
        parent = "\n".join([
            "import json,os,signal,subprocess,sys,time",
            "from pathlib import Path",
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)",
            "ready = [Path(sys.argv[1]).with_name(Path(sys.argv[1]).stem + f'-child-{i}.json') for i in range(4)]",
            "children = [subprocess.Popen([sys.executable, '-c', sys.argv[2], str(path)]) for path in ready]",
            "deadline = time.monotonic() + 3",
            "while not all(path.is_file() for path in ready) and time.monotonic() < deadline: time.sleep(.01)",
            "assert all(path.is_file() for path in ready), 'children did not publish ready state'",
            "Path(sys.argv[1]).write_text(json.dumps({'pids': [os.getpid()] + [p.pid for p in children], 'pgid': os.getpgrp(), 'child_states': [json.loads(path.read_text()) for path in ready]}))",
            "time.sleep(30)",
        ])
        recorded = []

        def checks():
            try:
                # 覆盖有限超时、无限等待、业务正常返回 124 与 check=True。
                argument = "spaces 'quotes' \"double\" $HOME; & % café\nsecond line"
                payload = "import os,sys; print(os.getcwd()); print(os.environ['SAFE_VALUE']); print(sys.argv[1]); print('stderr!', file=sys.stderr); sys.exit(int(sys.argv[2]))"
                for timeout, code in [(None, 0), (3, 7), (3, 124)]:
                    kwargs = {"timeout": timeout, "cwd": str(directory), "env": {"SAFE_VALUE": argument}}
                    kwargs["check"] = False
                    result = run([sys.executable, "-c", payload, argument, str(code)], **kwargs)
                    assert result == (code, f"{directory}\n{argument}\n{argument}\n", "stderr!\n"), result
                if patched == "True":
                    try:
                        run([sys.executable, "-c", "raise SystemExit(7)"], timeout=3)
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError("check=True accepted nonzero exit")
                # 重复超时，覆盖 leader 已收 TERM、后代忽略 TERM 的情况。
                for attempt in range(2):
                    ready = directory / f"tree-{attempt}.json"
                    before = len(ticks)
                    started = time.monotonic()
                    try:
                        descendant = leaf if attempt == 0 else "import os; os.setsid(); " + leaf
                        run([sys.executable, "-c", parent, str(ready), descendant], timeout=2.0)
                    except TimeoutError:
                        pass
                    else:
                        raise AssertionError("missing TimeoutError")
                    assert time.monotonic() - started < 5, "timeout cleanup stalled"
                    data = json.loads(ready.read_text())
                    recorded.extend(data["pids"])
                    assert data["pgid"] != os.getpgrp(), "command shares service group"
                    assert data["pgid"] != os.getpgid(sentinel.pid), "command shares sentinel group"
                    assert {row["pid"] for row in data["child_states"]} == set(data["pids"][1:])
                    for row in data["child_states"]:
                        if attempt == 0:
                            assert row["pgid"] == row["sid"] == data["pgid"]
                        else:
                            assert row["pgid"] == row["sid"] == row["pid"], "child did not actually escape"
                    # 返回超时的当下就必须完成终止，不能靠调用方等回收。
                    assert not any(live(pid) for pid in data["pids"]), [(pid, state(pid)) for pid in data["pids"]]
                    assert all(state(pid) == "gone" for pid in data["pids"]), "supervisor left zombies"
                    # 扫描整个组，包含未写入 ready 的中间 shell。
                    remaining = []
                    for entry in Path("/proc").iterdir():
                        if entry.name.isdigit():
                            try:
                                fields = (entry / "stat").read_text().split(")", 1)[1].split()
                            except (FileNotFoundError, ProcessLookupError):
                                continue
                            if int(fields[2]) == data["pgid"] and fields[0] not in {"Z", "X"}:
                                remaining.append(int(entry.name))
                    assert not remaining, remaining
                    assert sentinel.poll() is None, "unrelated process was killed"
                    assert len(ticks) - before >= 30, f"hub stalled: {len(ticks) - before} ticks"
                print("PASS", "ticks", len(ticks), "states", [(pid, state(pid)) for pid in recorded])
            except BaseException as exc:
                errors.append(exc)
            finally:
                stopped.set()

        counter = gevent.spawn(ticker)
        try:
            if off_hub == "True":
                thread = threading.Thread(target=checks)
                thread.start()
                while thread.is_alive():
                    gevent.sleep(0.01)
                thread.join()
            else:
                checks()
            if errors:
                raise errors[0]
        finally:
            stopped.set()
            counter.join(timeout=1)
            # 失败清理同样先核对命令归属，不能对可能已复用的 PGID 发信号。
            for attempt in range(2):
                ready = directory / f"tree-{attempt}.json"
                if not ready.is_file():
                    continue
                data = json.loads(ready.read_text())
                for pid in data["pids"]:
                    if live(pid):
                        try:
                            command = Path(f"/proc/{pid}/cmdline").read_bytes()
                            if leaf.encode() in command:
                                pgid = os.getpgid(pid)
                                if pgid == data["pgid"] and pgid != os.getpgrp():
                                    os.killpg(pgid, signal.SIGKILL)
                                os.kill(pid, signal.SIGKILL)
                        except (FileNotFoundError, ProcessLookupError):
                            pass
            sentinel.kill()
            sentinel.wait()
        '''
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(_BACKEND), str(tmp_path), str(patched), str(off_hub)],
        cwd=str(tmp_path),
        env={**os.environ, "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "PASS" in proc.stdout
