"""Readiness probes for the local worker. No model invocation or pairing."""
from datetime import date, timedelta
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.request import Request, build_opener

import plans
import scheduler
import sources


TUTOR = Path(__file__).resolve().parents[2] / 'deep-book-tutor'


def compatible():
    marker = TUTOR / 'assets/agent-protocol.txt'
    if not marker.is_file() or marker.read_text(encoding='utf8').strip() != '1':
        raise RuntimeError('请在同级目录安装支持协议 1 的 deep-book-tutor')
    for path in ('scripts/extract_source.py', 'scripts/tutor.py', 'assets/reader.html',
                 'assets/reader.css', 'assets/typography.css', 'assets/tutor.css', 'assets/tutor.js'):
        if not (TUTOR / path).is_file() or not (TUTOR / path).read_bytes().strip():
            raise RuntimeError('请重新安装完整的 deep-book-tutor，缺少 ' + path)
    import production
    for module in (production.extract_source, production.tutor):
        if Path(module.__file__).resolve().parent != (TUTOR / 'scripts').resolve():
            raise RuntimeError('请核对同级 deep-book-tutor，检测到其他位置的制作模块')
    for module, names in ((production.extract_source, ('run',)),
                          (production.tutor, ('build', 'paragraphs', 'read', 'revision', 'save',
                                              'source_reader', 'string'))):
        if not all(callable(getattr(module, name, None)) for name in names):
            raise RuntimeError('同级 deep-book-tutor 制作接口不完整，请重新安装')
    return '协议 1'


def browser():
    import reader_check
    with reader_check.sync_playwright() as pw:
        chromium = pw.chromium.launch()
        chromium.close()
    return 'Chromium'


def model():
    program = 'codex.exe' if os.name == 'nt' else 'codex'
    cli = next((Path(base) / program for base in os.get_exec_path()
                if Path(base).is_absolute() and (Path(base) / program).is_file()
                and os.access(Path(base) / program, os.X_OK)), None)
    if not cli:
        raise RuntimeError('找不到 Codex CLI')
    login = subprocess.run([cli, 'login', 'status'], cwd=Path(__file__).parent,
                           capture_output=True, timeout=30,
                           env={k: v for k, v in os.environ.items() if k != 'CODEX_API_KEY'})
    if login.returncode:
        raise RuntimeError('请先在本机登录 Codex CLI')
    return str(cli.resolve())


def storage():
    plans.HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=plans.HOME) as tmp:
        path = Path(tmp) / 'probe'
        path.write_bytes(b'ok')
        path.replace(path.with_suffix('.saved'))
    return '已验证本机计划目录写入与改名'


def network():
    request = Request(sources.PUBLIC[0]['url'], method='HEAD')
    with build_opener(sources._NoRedirect).open(request, timeout=12) as response:
        if response.status != 200:
            raise RuntimeError('示例镜像未返回 200')
    return '示例镜像 HEAD 成功'


def schedule():
    if os.name != 'nt':
        raise RuntimeError('定时任务需要 Windows')
    # A unique non-plan directory cannot be ticked even if the probe is interrupted.
    with tempfile.TemporaryDirectory(dir=plans.HOME, prefix='probe-') as tmp:
        day = (date.today() + timedelta(days=7)).isoformat()
        try:
            result = scheduler.register(Path(tmp), '12:00', day)
            if not result.get('registered') or not result.get('next'):
                raise RuntimeError('无法确认下次触发')
        finally:
            try:
                if scheduler.remove(Path(tmp))['registered']:
                    raise RuntimeError('注销失败')
            except Exception as exc:
                raise RuntimeError('请核对临时任务 ' + scheduler._request('status', tmp)['task']) from exc
    return '已创建并注销临时任务'


def pdf():
    if shutil.which('pdftotext'):
        return 'pdftotext'
    if importlib.util.find_spec('pypdf'):
        return 'pypdf'
    raise RuntimeError('PDF 需 pdftotext 或 pypdf')


def doctor(check_network=False, check_scheduler=False):
    checks = dict(storage=storage, tutor=compatible, browser=browser, model=model)
    required = list(checks)
    checks['pdf'] = pdf
    if check_network:
        checks['network'] = network
    if check_scheduler:
        checks['scheduler'] = schedule
    results = {}
    for name, run in checks.items():
        try:
            results[name] = dict(ok=True, detail=run())
        except Exception as exc:
            results[name] = dict(ok=False, error=str(exc)[:300])
    for name in ('network', 'scheduler'):
        results.setdefault(name, dict(ok=None, detail='未检查'))
    return dict(local_ready=all(results[key]['ok'] for key in required), checks=results)
