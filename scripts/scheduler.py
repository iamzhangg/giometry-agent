"""Per-user Windows wake-ups. The queue enforces eligibility and daily limits."""
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def _request(action, plan_dir, at=None, day=None, *, poll=False):
    plan = Path(plan_dir).resolve()
    digest = hashlib.sha256(os.path.normcase(str(plan)).encode()).hexdigest()
    data = dict(action=action, task='Giometry-Agent-' + digest[:32],
                owner='giometry-agent/1 ' + digest)
    if action != 'register':
        return data
    if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', at or ''):
        raise ValueError('时间须为本地 HH:MM')
    if day is not None:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError('日期须为 YYYY-MM-DD')
        if datetime.fromisoformat(day + 'T' + at) <= datetime.now():
            raise ValueError('一次性任务需要将来的时间')
    agent = Path(__file__).resolve().with_name('agent.py')
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    if not (plan.is_dir() and agent.is_file() and pythonw.is_file()):
        raise RuntimeError('无法找到计划目录、agent.py 或 pythonw.exe')
    # Task Scheduler expands environment references in action properties.
    if any('%' in str(path) for path in (pythonw, agent, plan)):
        raise ValueError('定时任务路径不能包含百分号')
    return dict(data, at=at, day=day, poll=poll, interpreter=str(pythonw), cwd=str(agent.parent),
                arguments=subprocess.list2cmdline(['-X', 'utf8', str(agent), 'tick', str(plan)]))


def _invoke(request):
    if os.name != 'nt':
        raise RuntimeError('此调度器需要 Windows 任务计划程序')
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    # Only fixed, trusted source is executable. Paths and times travel as JSON data.
    script = Path(__file__).with_name('scheduler.ps1').read_text(encoding='utf8')
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
                            env=dict(os.environ, GIOMETRY_REQUEST=json.dumps(request)),
                            capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('Windows 任务计划操作失败，请检查当前用户权限和任务计划服务')
    response = json.loads(result.stdout)
    if 'error' in response:
        raise RuntimeError('任务计划操作失败：' + response['error'])
    return response


def register(plan_dir: Path, at: str, day: str | None = None, *, poll=False) -> dict:
    return _invoke(_request('register', plan_dir, at, day, poll=poll))


def remove(plan_dir: Path) -> dict:
    return _invoke(_request('remove', plan_dir))


def status(plan_dir: Path) -> dict:
    return _invoke(_request('status', plan_dir))
